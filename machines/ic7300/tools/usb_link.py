#!/usr/bin/env python3
"""Make the emulated IC-7300 look to ham software like a real IC-7300 on USB.

A real IC-7300's USB socket is a hub with two devices behind it: a CP2102 serial bridge (CI-V,
plus DTR/RTS for keying) and a PCM2901 sound card (receive audio out, modulation in). WSJT-X,
fldigi, hamlib and friends are set up against exactly that pair. This makes the same pair on
the host and joins them to a running webpanel.py:

  - a serial port: a pseudo-terminal joined to the radio's CI-V (through the panel's CI-V hub),
    with a stable name, $XDG_RUNTIME_DIR/icom-emu/ic7300-cat by default;
  - a sound card: card "IC7300", an ALSA loopback (snd-aloop; README.md "USB: the radio as
    ham software sees it" says why that and how to load it). Programs use its device 1 for
    both directions, "plughw:CARD=IC7300,DEV=1": capture is the radio's receive audio as its
    USB codec has it, before AF gain (GET /usbaf.pcm; the speaker, GET /audio.pcm, from a
    panel without it), playback is the radio's modulation input (POST /mic.pcm).

    usb_link.py --panel http://127.0.0.1:8799 --civ 127.0.0.1:50073
    webpanel.py --audio --usb ...     # the same, started and stopped with the panel

then, for instance:
    rigctl -m 3073 -r $XDG_RUNTIME_DIR/icom-emu/ic7300-cat f
    WSJT-X: Rig IC-7300, serial port that path, PTT CAT; audio in/out plughw:CARD=IC7300,DEV=1

What the radio would do and this does too:
  - The serial port is the radio's own USB CI-V UART (--uart; webpanel.py --usb gives it):
    the IC-7300's CP2102 is wired to SCIF1, a CI-V port of its own, and the firmware does
    the rest there, as on the radio: its answers, its transceive broadcasts, the echo when
    SET > Connectors > CI-V > CI-V USB Echo Back is ON. When CI-V USB Port is set to "Link to
    [REMOTE]" the firmware switches the bridge onto the [REMOTE] line, and the port moves to
    the CI-V hub with it (UartPort says how).
  - Without --uart, the old route (kept for one release, webpanel.py --usb-tap): a filtered
    tap on the [REMOTE] bus that passes only what an unlinked port would carry, sending the
    program's frames one at a time so they don't collide (CatPort).
  - Played audio reaches the transmitter only when the radio's modulation source for the
    current mode includes USB: SET > Connectors > MOD Input > DATA OFF MOD for a plain mode,
    DATA MOD for a data mode (USB-D and the like), read from the radio over CI-V at the start
    of each burst. Otherwise it goes nowhere, as on the radio, and the log says why.
  - Nothing is held open that nobody uses: the speaker stream (and with it the live receiver
    behind the radio, a shared KiwiSDR perhaps) runs only while a program has the capture
    side open, and the modulation input only while one has the playback side open.

What it can't do: DTR and RTS. A Linux pseudo-terminal has no modem lines at all (TIOCMGET
and TIOCMSET fail with ENOTTY), so "PTT method DTR/RTS" and USB SEND / USB Keying can't be
used; key with CAT (CI-V 1C 00), which WSJT-X, fldigi and hamlib all support. See README.md.

Transmit is the emulator's only: the audio goes to the DSP model's TX path (GET /txaudio.pcm
and the Po meter show it). Nothing here can reach an antenna.

Other radios (2026-11-23): --radio ic9700 does the same for the IC-9700 (machines/ic9700/notes/usb.md). Its emulator has no web panel: the codec's two ends are QEMU sockets (--audio-rx, the
receivers out as stereo, MAIN left and SUB right, as the real radio's codec; --audio-tx, the
modulation in), and the CI-V is its USB (A) port's own hub. Without its sound card, --stand-in
DIR puts two named pipes where the card would be (DIR/capture, DIR/playback), which a check
can use at any emulator speed. The defaults are the IC-7300's and do what they always did.
"""

from __future__ import annotations

import argparse
import fcntl
import http.client
import json
import os
import pty
import select
import signal
import socket
import ssl
import subprocess
import sys
import threading
import time
import tty
from pathlib import Path
from urllib.parse import urlsplit

sys.path.insert(0, str(Path(__file__).resolve().parent))
from civ_hub import parse_hostport  # noqa: E402

RATE = 48000                        # the panel's audio: s16le mono 48 kHz
CHUNK = 960                         # 10 ms of it, in bytes
RADIO = 0x94                        # the IC-7300's default CI-V address
# Our own address for the questions we ask the radio, so the answers can be told apart from
# the ones meant for the program on the serial port (which normally uses E0).
SELF = 0xE1

# SET > Connectors > MOD Input (CI-V 1A 05, IC-7300 CI-V reference; checked on the emulator's
# own screens): 0 MIC, 1 ACC, 2 MIC,ACC, 3 USB. DATA OFF MOD applies in a plain mode,
# DATA MOD in a data mode (1A 06 says which).
ITEM_DATA_OFF_MOD = b"\x00\x66"
ITEM_DATA_MOD = b"\x00\x67"
MOD_SOURCES = {0: "MIC", 1: "ACC", 2: "MIC,ACC", 3: "USB"}

# What differs between radios. The IC-9700's MOD Input items (SET > Connectors > MOD Input) are
# 1A 05 0115 DATA OFF MOD and 0116 DATA MOD, values 0-5 (6 is refused): found on the emulator
# (23 Nov), where 0112-0114 read the three 50 % MOD levels and 0115/0116 the defaults MIC,ACC
# and ACC, in the manual's menu order. The names are the firmware's own strings, in the
# IC-7300's order for the first four. Its codec is stereo: MAIN left, SUB right.
RADIOS = {
    "ic7300": dict(addr=0x94, card="IC7300", mod_items=(ITEM_DATA_OFF_MOD, ITEM_DATA_MOD),
                   mod_sources=MOD_SOURCES, channels=1),
    "ic9700": dict(addr=0xA2, card="IC9700", mod_items=(b"\x01\x15", b"\x01\x16"),
                   mod_sources={0: "MIC", 1: "ACC", 2: "MIC,ACC", 3: "USB", 4: "MIC,USB",
                                5: "LAN"}, channels=2),
}


def log(msg: str) -> None:
    print(f"usb_link: {msg}", flush=True)


def civ_frames(buf: bytearray, jams: bool = False):
    """Pop the complete CI-V frames (FE FE ... FD) off the front of buf, dropping junk.

    With jams, a collision signal (FC between frames) comes out as the frame b"\\xfc"."""
    while True:
        start = buf.find(b"\xfe\xfe")
        junk = buf[:start] if start >= 0 else buf
        if jams and b"\xfc" in junk:
            yield b"\xfc"
        if start < 0:
            del buf[:-1 if buf.endswith(b"\xfe") else len(buf)]
            return
        end = buf.find(b"\xfd", start)
        if end < 0:
            del buf[:start]
            return
        f = bytes(buf[start:end + 1])
        del buf[:end + 1]
        # a frame's preamble may be FE FE FE...: strip to the last FE of the run
        while len(f) > 3 and f[2] == 0xFE:
            f = f[1:]
        yield f


class CatPort:
    """The CP2102: a pseudo-terminal whose other end is the radio's CI-V.

    The program opens the slave (through the symlink); this side holds the master and a TCP
    connection to the panel's CI-V hub. While no program has the port open the master reports
    POLLHUP, and the radio's frames are dropped rather than queued for whoever opens it next.

    The machine's CI-V is the [REMOTE] jack's single-wire bus (SCIF0, with its echo), which is
    also where the radio's CP2102 sits, behind an analog switch (notes/ic7300-signal-chain.md).
    On that bus a frame that arrives while the radio is still hearing its own answer collides:
    the radio sends a jam (FC) and repeats the answer. Programs on a USB port don't expect that
    (hamlib took the repeat as the answer to its next command, and read 14.1 MHz as 141 kHz),
    so the program's frames go to the radio one at a time: each waits for the answer to the
    one before (or ANSWER_S without one) and then for GUARD_S of quiet on the bus. A jam
    that still happens is passed on, which hamlib answers by sending again.
    """

    GUARD_S = 0.03
    ANSWER_S = 0.3      # the emulated radio answers in about 45 ms

    def __init__(self, civ: str, link: Path, radio: int = RADIO, trace: bool = False):
        self.civ = civ
        self.link = link
        self.radio = radio
        self.trace = trace              # log every frame across the port (--trace)
        self.master, slave = pty.openpty()
        self.name = os.ttyname(slave)
        # Raw from the start: a cooked pty would echo the radio's bytes straight back into
        # the master, and so to the radio, until the program set its own modes.
        tty.setraw(slave)
        os.close(slave)
        link.parent.mkdir(parents=True, exist_ok=True)
        tmp = link.with_name(link.name + ".new")
        tmp.unlink(missing_ok=True)
        tmp.symlink_to(self.name)
        tmp.replace(link)               # atomic, so a program never finds the name missing
        self.app_addr = 0xE0            # the program's own address, learned from its frames
        self.stop = threading.Event()
        self.thread = threading.Thread(target=self._run, daemon=True, name="cat-port")

    def start(self) -> "CatPort":
        self.thread.start()
        return self

    def close(self) -> None:
        self.stop.set()
        try:
            if os.readlink(self.link) == self.name:
                self.link.unlink()
        except OSError:
            pass

    def wanted(self, f: bytes, pending: int | None) -> bool:
        """Is this bus frame one the program on the USB port would see?

        pending is the command byte the program is waiting on an answer to, or None."""
        if f == b"\xfc":
            return True                 # a collision: the program must send again
        if len(f) < 6 or f[3] != self.radio:
            return False                # only the radio's own frames
        if f[2] == 0x00:
            return True                 # its broadcasts (CI-V transceive)
        # An answer to this program's address, but only the answer to what it asked. Others on
        # the bus may use the same address: the panel's own rf_bridge.py polls 03 and 04 as
        # E0 every 10 s, and WSJT-X, getting one of those answers in the middle of its own
        # exchange, stopped with "Rig Control Error". A real USB port carries no such frames.
        return f[2] == self.app_addr and pending is not None and f[4] in (0xFB, 0xFA, pending)

    def _connect(self) -> socket.socket:
        while not self.stop.is_set():
            try:
                c = socket.create_connection(parse_hostport(self.civ), timeout=3)
                c.setsockopt(socket.IPPROTO_TCP, socket.TCP_NODELAY, 1)
                c.settimeout(None)
                return c
            except OSError:
                time.sleep(1)
        raise OSError("stopped")

    def _run(self) -> None:
        hub = self._connect()
        from_hub, from_app = bytearray(), bytearray()
        queue: list[bytes] = []         # the program's frames, not yet sent to the radio
        poll = select.poll()
        poll.register(self.master, select.POLLIN)
        poll.register(hub, select.POLLIN)
        app_open = False
        last_heard = 0.0                # when the bus last carried anything
        awaiting = 0.0                  # when we sent a frame the radio hasn't answered yet
        pending = None                  # and its command byte
        while not self.stop.is_set():
            events = dict(poll.poll(10 if queue else 200))
            m = events.get(self.master, 0)
            app_open = not (m & select.POLLHUP)
            if m & select.POLLIN:
                try:
                    from_app += os.read(self.master, 4096)
                except OSError:
                    from_app.clear()
                for f in civ_frames(from_app):
                    if len(f) >= 6:
                        self.app_addr = f[3]
                    queue.append(f)
            elif m & select.POLLHUP:
                queue.clear()
                time.sleep(0.1)         # nobody on the port: don't spin on the hangup
            if events.get(hub.fileno(), 0):
                try:
                    data = hub.recv(4096)
                except OSError:
                    data = b""
                if not data:
                    hub = self._reconnect(poll, hub)
                    from_hub.clear()
                    continue
                from_hub += data
                last_heard = time.monotonic()
                for f in civ_frames(from_hub, jams=True):
                    ours = self.wanted(f, pending)
                    if self.trace:
                        log(f"{time.time() % 60:6.3f} bus  {f.hex(' ')}"
                            + ("" if ours else "  (not for the port)"))
                    if ours and f[2:3] != b"\x00":
                        awaiting, pending = 0.0, None   # answered (or jammed): ours again
                    if app_open and ours:
                        try:
                            os.write(self.master, f)
                        except OSError:
                            pass        # the program stopped reading; a real port drops too
            # One frame at a time: the next waits for the radio's answer to the last (or
            # ANSWER_S without one), then for GUARD_S of quiet.
            now = time.monotonic()
            if queue and now - awaiting > self.ANSWER_S and now - last_heard > self.GUARD_S:
                try:
                    f = queue.pop(0)
                    if self.trace:
                        log(f"{time.time() % 60:6.3f} port {f.hex(' ')}")
                    hub.sendall(f)
                    awaiting = last_heard = time.monotonic()
                    pending = f[4] if len(f) > 5 else None
                except OSError:
                    hub = self._reconnect(poll, hub)
        hub.close()
        os.close(self.master)

    def _reconnect(self, poll, hub: socket.socket) -> socket.socket:
        log("CI-V hub connection lost; reconnecting")
        poll.unregister(hub)
        hub.close()
        hub = self._connect()
        poll.register(hub, select.POLLIN)
        return hub


def connect_stream(addr: str, timeout: float = 3) -> socket.socket:
    """A UNIX socket path or a HOST:PORT."""
    if "/" in addr:
        s = socket.socket(socket.AF_UNIX, socket.SOCK_STREAM)
        s.settimeout(timeout)
        s.connect(addr)
    else:
        s = socket.create_connection(parse_hostport(addr), timeout=timeout)
        s.setsockopt(socket.IPPROTO_TCP, socket.TCP_NODELAY, 1)
    s.settimeout(None)
    return s


class UartPort(CatPort):
    """The CP2102 as the IC-7300 has it (2026-11-23): its own CI-V UART, not a tap on [REMOTE].

    The radio's USB bridge is wired to SCIF1, a second CI-V receiver and transmitter of its
    own, and joined to the [REMOTE] line by an analog switch only when SET > Connectors > CI-V
    > CI-V USB Port is "Link to [REMOTE]" (README.md, "USB: the radio as ham software sees
    it"; machines/ic7300/hw/ic7300.c, ic7300_usb_attach). So this is a wire, not a filter:
      - Unlinked (the default since firmware 1.40), the pseudo-terminal is joined byte for
        byte to the emulator's SCIF1 socket (`uart`). The firmware answers there, sends its
        transceive broadcasts there, and echoes the program's bytes there when CI-V USB Echo
        Back is ON; nothing else is on that line, so nothing needs filtering or pacing.
      - Linked, the switch puts the bridge on the [REMOTE] bus: the pseudo-terminal is joined
        to the CI-V hub (`civ`) and hears everything on it, its own bytes included, which a
        single wire returns to whoever sent them. Collisions and the radio's jam (FC) then
        reach the program as they would on the radio.
    `linked` says which (the panel's GET /usb, the machine's usb-linked: the switch as the
    firmware drives it); it is asked every POLL_S, so changing the setting on the radio moves
    the port within a second. The program's port stays open across the change.
    """

    POLL_S = 1.0

    def __init__(self, uart: str, civ: str, link: Path, linked=None, radio: int = RADIO,
                 trace: bool = False):
        super().__init__(civ, link, radio, trace)
        self.uart = uart
        self.linked = linked or (lambda: False)
        self.thread.name = "uart-port"

    def _attach(self, linked: bool) -> socket.socket:
        where = self.civ if linked else self.uart
        while not self.stop.is_set():
            try:
                return connect_stream(where)
            except OSError:
                time.sleep(0.5)
        raise OSError("stopped")

    def _run(self) -> None:
        try:
            linked = bool(self.linked())
        except (OSError, ValueError, KeyError, http.client.HTTPException):
            linked = False      # the panel isn't answering yet; the next poll will tell
        up = self._attach(linked)
        log("CI-V USB Port: " + ("Link to [REMOTE] (the CI-V hub)" if linked else
                                 f"Unlink from [REMOTE] (the radio's USB UART, {self.uart})"))
        poll = select.poll()
        poll.register(self.master, select.POLLIN)
        poll.register(up, select.POLLIN)
        asked = time.monotonic()
        while not self.stop.is_set():
            events = dict(poll.poll(200))
            m = events.get(self.master, 0)
            app_open = not (m & select.POLLHUP)
            if m & select.POLLIN:
                try:
                    data = os.read(self.master, 4096)
                except OSError:
                    data = b""
                if data:
                    if self.trace:
                        log(f"{time.time() % 60:6.3f} port {data.hex(' ')}")
                    try:
                        up.sendall(data)
                    except OSError:
                        pass            # reattached below
                    if linked:
                        os.write(self.master, data)     # the wire's own echo
            elif m & select.POLLHUP:
                time.sleep(0.1)         # nobody on the port: don't spin on the hangup
            if events.get(up.fileno(), 0):
                try:
                    data = up.recv(4096)
                except OSError:
                    data = b""
                if not data:
                    log("CI-V connection lost; reconnecting")
                    poll.unregister(up)
                    up.close()
                    up = self._attach(linked)
                    poll.register(up, select.POLLIN)
                    continue
                if self.trace:
                    log(f"{time.time() % 60:6.3f} {'bus ' if linked else 'uart'} {data.hex(' ')}")
                if app_open:
                    try:
                        os.write(self.master, data)
                    except OSError:
                        pass            # the program stopped reading; a real port drops too
            if time.monotonic() - asked > self.POLL_S:
                asked = time.monotonic()
                try:
                    now_linked = bool(self.linked())
                except (OSError, ValueError, KeyError, http.client.HTTPException):
                    now_linked = linked
                if now_linked != linked:
                    linked = now_linked
                    poll.unregister(up)
                    up.close()
                    up = self._attach(linked)
                    poll.register(up, select.POLLIN)
                    log("CI-V USB Port changed to " + ("Link to [REMOTE]" if linked
                                                       else "Unlink from [REMOTE]"))
        up.close()
        os.close(self.master)


class Radio:
    """Questions to the radio over the CI-V hub, from our own address (SELF)."""

    def __init__(self, civ: str, radio: int = RADIO,
                 mod_items: tuple[bytes, bytes] = (ITEM_DATA_OFF_MOD, ITEM_DATA_MOD),
                 mod_sources: dict[int, str] = MOD_SOURCES):
        self.civ, self.radio = civ, radio
        self.mod_items, self.mod_sources = mod_items, mod_sources

    def ask(self, cmd: bytes, timeout: float = 2.0, tries: int = 3) -> bytes | None:
        """Send FE FE radio SELF cmd FD; the answer's payload after the command, or None.

        Only an answer that repeats the command counts: on the shared bus the radio may also
        send us a repeat of an earlier answer after a collision (CatPort says why), and the
        first version of this took one of those for DATA MOD and read it as "?"."""
        for _ in range(tries):
            r = self._ask(cmd, timeout)
            if r is not None:
                return r or None
        return None

    def _ask(self, cmd: bytes, timeout: float) -> bytes | None:
        try:
            with socket.create_connection(parse_hostport(self.civ), timeout=timeout) as c:
                c.sendall(bytes([0xFE, 0xFE, self.radio, SELF]) + cmd + b"\xfd")
                buf, t0 = bytearray(), time.monotonic()
                c.settimeout(0.2)
                while time.monotonic() - t0 < timeout:
                    try:
                        data = c.recv(256)
                    except socket.timeout:
                        continue
                    if not data:
                        return None
                    buf += data
                    for f in civ_frames(buf):
                        if f[2] == SELF and f[3] == self.radio:
                            body = f[4:-1]
                            if body[:1] == b"\xfa":
                                return b""          # refused: no point asking again
                            if body.startswith(cmd):
                                return body[len(cmd):]
        except OSError:
            pass
        return None

    def mod_source(self) -> tuple[str, bool] | None:
        """(the modulation source for the current mode, whether that includes USB)."""
        data = self.ask(b"\x1a\x06")
        if not data:
            return None
        item = self.mod_items[1] if data[0] else self.mod_items[0]
        v = self.ask(b"\x1a\x05" + item)
        if not v:
            return None
        name = self.mod_sources.get(v[0], f"? ({v[0]})")
        return ("DATA MOD " if data[0] else "DATA OFF MOD ") + name, "USB" in name


def substream_open(card: str, dev: int, stream: str) -> bool:
    """Has a program opened this side of the loopback? ("c" capture, "p" playback)"""
    try:
        return not Path(f"/proc/asound/{card}/pcm{dev}{stream}/sub0/status").read_text() \
            .startswith("closed")
    except OSError:
        return False


class AlsaCard:
    """The snd-aloop card: programs use its device 1, this side device 0 (plughw both ends,
    so either side's format is converted)."""

    def __init__(self, card: str):
        self.card = card

    def listening(self) -> bool:
        return substream_open(self.card, 1, "c")

    def playing(self) -> bool:
        return substream_open(self.card, 1, "p")

    def open_player(self, channels: int = 1):
        """aplay into the loopback, or None while no program has the capture side open."""
        if not self.listening():
            return None
        return subprocess.Popen(["aplay", "-q", "-D", f"plughw:{self.card},0,0", "-t", "raw",
                                 "-f", "S16_LE", "-r", str(RATE), "-c", str(channels),
                                 "--buffer-time=200000"],
                                stdin=subprocess.PIPE, stderr=subprocess.DEVNULL)

    def open_recorder(self):
        """arecord from the loopback, or None while no program has the playback side open."""
        if not self.playing():
            return None
        return subprocess.Popen(["arecord", "-q", "-D", f"plughw:{self.card},0,0", "-t", "raw",
                                 "-f", "S16_LE", "-r", str(RATE), "-c", "1",
                                 "--buffer-time=200000"],
                                stdout=subprocess.PIPE, stderr=subprocess.DEVNULL)


class _Pipe:
    """A named pipe end with the face of an aplay/arecord process (stdin / stdout)."""

    def __init__(self, fd: int, write: bool):
        f = os.fdopen(fd, "wb" if write else "rb", buffering=0)
        self.stdin, self.stdout = (f, None) if write else (None, f)
        self.f = f

    def terminate(self) -> None:
        try:
            self.f.close()
        except OSError:
            pass

    def wait(self) -> None:
        pass


class FifoCard:
    """A stand-in for a sound card that is not loaded: two named pipes in a directory.

    DIR/capture carries what the card's capture side would (a program reads it: s16le at
    RATE, the radio's channels) and DIR/playback takes what its playback side would (a
    program writes it: s16le mono at RATE). "A program has it open" is the pipe's own rule:
    the capture pipe is written only while a reader has it open (opening it for writing
    without blocking fails until then), and the playback pipe is read until its writer
    closes it. A pipe has no clock: the audio moves at the emulator's pace, whatever that is
    against the wall clock, which is what makes it usable for checks on a slow emulator.
    """

    def __init__(self, directory: Path):
        self.dir = Path(directory)
        self.dir.mkdir(parents=True, exist_ok=True)
        self.capture, self.playback = self.dir / "capture", self.dir / "playback"
        for p in (self.capture, self.playback):
            if not p.is_fifo():
                p.unlink(missing_ok=True)
                os.mkfifo(p)

    def listening(self) -> bool:
        return True                 # a reader that left shows up as a broken pipe

    def playing(self) -> bool:
        return True                 # a writer that left shows up as the end of the data

    def open_player(self, channels: int = 1):
        try:
            fd = os.open(self.capture, os.O_WRONLY | os.O_NONBLOCK)
        except OSError:
            return None             # ENXIO: nobody reading yet
        os.set_blocking(fd, True)
        return _Pipe(fd, True)

    def open_recorder(self):
        # A blocking open would wait for a writer with no way to stop it, and a read on a
        # writer-less pipe is the end of the data. So open without blocking and wait up to a
        # second for the first bytes: Linux reports a fresh read end ready only once a writer
        # has sent something (or come and gone since the open), not merely for being empty.
        fd = os.open(self.playback, os.O_RDONLY | os.O_NONBLOCK)
        if select.select([fd], [], [], 1.0)[0]:
            os.set_blocking(fd, True)
            return _Pipe(fd, False)
        os.close(fd)
        return None


class SocketAudio:
    """An emulator's own audio sockets, in place of a web panel's HTTP streams: one UNIX
    socket the receive audio comes out of (s16le at RATE, `channels` interleaved) and one
    the modulation goes into (s16le mono at RATE). The IC-9700's hw/ic9700_audio.c usb-af
    and usb-mod. The emulator only counts the modulation while it is transmitting, and
    holds back a sender that is ahead of its clock rather than dropping."""

    def __init__(self, rx_path: str, tx_path: str):
        self.rx_path, self.tx_path = rx_path, tx_path

    def open_rx(self):
        s = socket.socket(socket.AF_UNIX, socket.SOCK_STREAM)
        s.connect(self.rx_path)
        return s

    def open_tx(self):
        s = socket.socket(socket.AF_UNIX, socket.SOCK_STREAM)
        s.connect(self.tx_path)
        return s


def as_card(card) -> "AlsaCard | FifoCard":
    return AlsaCard(card) if isinstance(card, str) else card


class Panel:
    """HTTP to webpanel.py (http or https, any path prefix)."""

    def __init__(self, url: str):
        u = urlsplit(url.rstrip("/"))
        self.https = u.scheme == "https"
        self.host = u.hostname
        self.port = u.port or (443 if self.https else 80)
        self.prefix = u.path

    def connect(self, timeout: float | None = 10) -> http.client.HTTPConnection:
        if self.https:
            # the panel's certificate is the private network's own cert or self-made
            ctx = ssl.create_default_context()
            ctx.check_hostname = False
            ctx.verify_mode = ssl.CERT_NONE
            return http.client.HTTPSConnection(self.host, self.port, timeout=timeout, context=ctx)
        return http.client.HTTPConnection(self.host, self.port, timeout=timeout)


class RxAudio:
    """The codec's receive side: the radio's audio into the loopback, while someone listens.

    The speaker stream holds the emulator's mix open, and with it any live receiver behind
    the radio (rf_bridge.py lets a KiwiSDR go when nobody listens). So it runs only while a
    program has the card's capture side open, and stops LINGER_S after the last one closes.
    """

    LINGER_S = 5.0

    def __init__(self, panel: Panel | None, card, channels: int = 1,
                 audio: SocketAudio | None = None):
        # card: an ALSA card id, or a FifoCard; audio: the emulator's own sockets instead of
        # the panel's GET /audio.pcm (then channels is what they carry: 2 for the IC-9700).
        self.panel, self.card = panel, as_card(card)
        self.channels, self.audio = channels, audio
        self.stop = threading.Event()
        self.thread = threading.Thread(target=self._run, daemon=True, name="rx-audio")

    def start(self) -> "RxAudio":
        self.thread.start()
        return self

    def _run(self) -> None:
        while not self.stop.is_set():
            # plughw: the program may already have set the loopback's format, and plug
            # converts. None while no program has the capture side open.
            play = self.card.open_player(self.channels)
            if play is None:
                time.sleep(0.5)
                continue
            log("a program is listening: streaming the radio's audio")
            try:
                self._stream(play)
            except (OSError, http.client.HTTPException) as e:
                log(f"receive audio: {e}; retrying")
                time.sleep(2)

    def _open_source(self):
        """(read(n) -> bytes, close()) for the radio's receive audio."""
        if self.audio:
            s = self.audio.open_rx()
            return s.recv, s.close
        # The codec's own tap, before AF gain and without the beeps (dsp.c, usbaf_frame), when
        # the panel has it (webpanel.py --usb); an older panel has only the speaker.
        for path in ("/usbaf.pcm", "/audio.pcm"):
            conn = self.panel.connect()
            conn.request("GET", self.panel.prefix + path)
            resp = conn.getresponse()
            if resp.status == 200:
                return (resp.read1 if hasattr(resp, "read1") else resp.read), conn.close
            body = resp.read(200)
            conn.close()
            if resp.status != 404:
                break
        raise OSError(f"GET {path}: {resp.status} {body!r}")

    def _stream(self, play) -> None:
        try:
            read, close = self._open_source()
        except BaseException:
            play.terminate()
            play.wait()
            raise
        last_open = time.monotonic()
        try:
            while not self.stop.is_set():
                data = read(CHUNK * self.channels)
                if not data:
                    raise OSError("the panel ended the audio stream" if not self.audio else
                                  "the emulator ended the audio stream")
                play.stdin.write(data)
                now = time.monotonic()
                if self.card.listening():
                    last_open = now
                elif now - last_open > self.LINGER_S:
                    log("nobody listening: speaker stream closed")
                    return
        finally:
            close()
            try:
                play.stdin.close()
            except OSError:
                pass
            play.terminate()
            play.wait()


class TxAudio:
    """The codec's modulation input: what programs play, into the radio's transmitter.

    It records the loopback while a program has the playback side open, and passes on only
    bursts of sound (a program like WSJT-X keeps its output open and plays silence between
    transmissions). At the start of each burst it asks the radio which modulation source the
    current mode uses, and forwards the burst to POST /mic.pcm only if that includes USB.
    """

    QUIET = 8                   # peak sample at or below this is silence (-72 dBFS)
    HANG_S = 1.0                # a burst ends after this much silence

    def __init__(self, panel: Panel | None, card, radio: Radio,
                 audio: SocketAudio | None = None):
        # card: an ALSA card id, or a FifoCard; audio: the emulator's modulation socket
        # instead of the panel's POST /mic.pcm.
        self.panel, self.card, self.radio = panel, as_card(card), radio
        self.audio = audio
        self.stop = threading.Event()
        self.thread = threading.Thread(target=self._run, daemon=True, name="tx-audio")
        self.bursts = 0         # bursts forwarded, for the log and the check script

    def start(self) -> "TxAudio":
        self.thread.start()
        return self

    def _run(self) -> None:
        while not self.stop.is_set():
            rec = self.card.open_recorder()     # None while nobody has the playback side open
            if rec is None:
                time.sleep(0.5)
                continue
            try:
                self._listen(rec)
            except (OSError, http.client.HTTPException) as e:
                log(f"modulation input: {e}")
                time.sleep(1)
            finally:
                rec.terminate()
                rec.wait()

    def _listen(self, rec: subprocess.Popen) -> None:
        # The burst's silence is counted in samples, not on the wall clock: the recording is
        # the clock (and a test can feed it faster than real time).
        hang = int(self.HANG_S * RATE * 2 / CHUNK)
        conn = None
        quiet = 0
        closed_since = None
        try:
            while not self.stop.is_set():
                data = rec.stdout.read(CHUNK)
                if not data:
                    raise OSError("arecord stopped")
                loud = max(abs(int.from_bytes(data[i:i + 2], "little", signed=True))
                           for i in range(0, len(data) - 1, 2)) > self.QUIET
                if conn is None and loud:
                    conn = self._begin_burst()
                    quiet = 0
                if conn:
                    self._send(conn, data)
                if conn is not None:
                    quiet = 0 if loud else quiet + 1
                    if quiet > hang:
                        self._end_burst(conn)
                        conn = None
                # stop recording once nobody has had the playback side open for 2 s
                now = time.monotonic()
                if self.card.playing():
                    closed_since = None
                elif closed_since is None:
                    closed_since = now
                elif now - closed_since > 2 and conn is None:
                    return
        finally:
            if conn:
                self._end_burst(conn)

    def _begin_burst(self):
        """Open the upload for a burst, or False to drop it (source isn't USB)."""
        src = self.radio.mod_source()
        if src is None:
            log("audio played, but the radio didn't say its modulation source; not sent")
            return False
        name, usb = src
        if not usb:
            log(f"audio played, but {name}: not sent to the transmitter "
                "(set SET > Connectors > MOD Input to USB)")
            return False
        if self.audio:
            conn = self.audio.open_tx()
            self.bursts += 1
            log(f"audio played, {name}: to the transmitter (burst {self.bursts})")
            return conn
        conn = self.panel.connect(timeout=10)
        conn.putrequest("POST", self.panel.prefix + "/mic.pcm")
        conn.putheader("Content-Type", "application/octet-stream")
        conn.putheader("Transfer-Encoding", "chunked")
        conn.endheaders()
        self.bursts += 1
        log(f"audio played, {name}: to the transmitter (burst {self.bursts})")
        return conn

    @staticmethod
    def _send(conn, data: bytes) -> None:
        if isinstance(conn, socket.socket):
            conn.sendall(data)          # the emulator's socket: raw samples
        else:
            conn.send(b"%x\r\n%b\r\n" % (len(data), data))

    def _end_burst(self, conn) -> None:
        if conn is False:
            return
        if isinstance(conn, socket.socket):
            # What is still queued in the emulator plays out after the close: the burst's
            # tail is the HANG_S of silence that ended it.
            conn.close()
            log(f"burst {self.bursts} ended")
            return
        try:
            conn.send(b"0\r\n\r\n")
            resp = conn.getresponse()
            body = resp.read()
            if resp.status != 200:
                log(f"POST /mic.pcm: {resp.status} {body[:200]!r}")
            else:
                dropped = json.loads(body).get("dropped_bytes", 0)
                log(f"burst {self.bursts} ended; the radio missed {dropped / (2 * RATE):.2f} s of it"
                    if dropped else f"burst {self.bursts} ended")
        except (OSError, http.client.HTTPException) as e:
            log(f"POST /mic.pcm: {e}")
        finally:
            conn.close()


def _interrupt(*_):
    raise KeyboardInterrupt


def main():
    ap = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    ap.add_argument("--radio", default="ic7300", choices=sorted(RADIOS),
                    help="which radio's USB this is (default ic7300); sets the defaults below")
    ap.add_argument("--panel", help="webpanel.py's URL (started with --audio); the IC-7300's "
                    "audio")
    ap.add_argument("--audio-rx", metavar="SOCK", help="instead of --panel: the emulator's "
                    "receive-audio socket (IC-9700: panel.py's RUN/usb-af.sock)")
    ap.add_argument("--audio-tx", metavar="SOCK", help="instead of --panel: the emulator's "
                    "modulation socket (IC-9700: RUN/usb-mod.sock)")
    ap.add_argument("--civ", required=True, help="the panel's CI-V hub, HOST:PORT")
    ap.add_argument("--uart", metavar="SOCK", help="the radio's own USB CI-V UART (IC-7300: "
                    "SCIF1, `-serial` number 1, a UNIX socket or HOST:PORT): the serial port "
                    "is joined to it, or to --civ while CI-V USB Port is Link to [REMOTE] "
                    "(UartPort). Without it, the old route: a filtered tap on --civ (CatPort)")
    ap.add_argument("--card", default=None, help="the snd-aloop card's id (default IC7300, "
                    "or the --radio's: IC9700)")
    ap.add_argument("--stand-in", metavar="DIR", help="no sound card: named pipes DIR/capture "
                    "and DIR/playback in its place (FifoCard)")
    ap.add_argument("--link", default=None, help="the serial port's name (default "
                    "$XDG_RUNTIME_DIR/icom-emu/ic7300-cat, or the --radio's)")
    ap.add_argument("--civ-addr", default=None, help="the radio's CI-V address (default 0x94, "
                    "or the --radio's: 0xA2)")
    ap.add_argument("--trace", action="store_true", help="log every CI-V frame: 'port' from "
                    "the program, 'bus' from the radio and the rest of the bus")
    args = ap.parse_args()
    prof = RADIOS[args.radio]
    card_id = args.card or prof["card"]
    if not args.panel and not (args.audio_rx and args.audio_tx):
        ap.error("give --panel, or --audio-rx and --audio-tx")
    if args.stand_in:
        card = FifoCard(Path(args.stand_in))
        card_id = f"stand-in-{card.dir.name}"
        where = f"stand-in pipes {card.capture} (capture), {card.playback} (playback)"
    else:
        if not Path(f"/proc/asound/{card_id}").exists():
            raise SystemExit(f"no sound card {card_id}: load snd-aloop (README.md, "
                             f"'USB: the radio as ham software sees it'), or use --stand-in")
        card = card_id
        where = f"sound card plughw:CARD={card_id},DEV=1"
    run = os.environ.get("XDG_RUNTIME_DIR") or f"/run/user/{os.getuid()}"
    link = Path(args.link or f"{run}/icom-emu/{args.radio}-cat")
    # One link per sound card: two would each stream into the same loopback substream and
    # take turns failing with "broken pipe" (seen with a second, tracing instance running).
    link.parent.mkdir(parents=True, exist_ok=True)
    lock = open(link.parent / f"{card_id}.lock", "w")
    try:
        fcntl.flock(lock, fcntl.LOCK_EX | fcntl.LOCK_NB)
    except OSError:
        raise SystemExit(f"another usb_link.py is using sound card {card_id}")
    radio_addr = int(args.civ_addr, 0) if args.civ_addr else prof["addr"]

    signal.signal(signal.SIGTERM, _interrupt)
    panel = Panel(args.panel) if args.panel else None
    audio = SocketAudio(args.audio_rx, args.audio_tx) if args.audio_rx else None
    channels = prof["channels"] if audio else 1     # the 7300's panel stream is mono
    radio = Radio(args.civ, radio_addr, prof["mod_items"], prof["mod_sources"])
    if args.uart:
        linked = None
        if panel:
            def linked():
                conn = panel.connect(timeout=3)
                try:
                    conn.request("GET", panel.prefix + "/usb")
                    return json.loads(conn.getresponse().read())["linked"]
                finally:
                    conn.close()
        cat = UartPort(args.uart, args.civ, link, linked, radio_addr, args.trace).start()
    else:
        cat = CatPort(args.civ, link, radio_addr, args.trace).start()
    rx = RxAudio(panel, card, channels, audio).start()
    tx = TxAudio(panel, card, radio, audio).start()
    log(f"serial port {link} -> {cat.name}; {where}")
    try:
        while True:
            time.sleep(3600)
    except KeyboardInterrupt:
        pass
    finally:
        rx.stop.set()
        tx.stop.set()
        cat.close()
        log("stopped")


if __name__ == "__main__":
    main()
