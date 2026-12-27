#!/usr/bin/env python3
"""usb_link.py without an emulator: the decisions about what crosses the virtual USB port.

    usb_link_test.py

A few seconds, no QEMU and no sound card. A stand-in CI-V hub plays the radio, including the
single-wire bus's habit of jamming (FC) and repeating its last answer when a frame lands
while it is still hearing that answer, and a stand-in panel records what reaches POST
/mic.pcm. Checks:
  1. The serial port carries the radio's answers to the program and its broadcasts, and
     nothing else on the bus: no echo, no other controller's commands or answers, not even
     answers to the program's own address that aren't to what it asked.
  2. Back-to-back commands each get their own answer (the bus guard), where without it the
     stand-in radio collides exactly as the emulator did.
  3. A jam is passed on, so the program can send again.
  4. While no program has the port open, the radio's frames are dropped, not queued for the
     next one to open it.
  5. Radio.ask takes only the answer to its own command, skipping a repeated earlier one.
  6. Played audio reaches the transmitter only when the MOD input includes USB; silence
     between bursts isn't sent.
  7. Other radios' pieces (--radio ic9700): the MOD Input items and names; the stand-in
     card's named pipes both ways; the emulator's sockets in place of the panel's HTTP
     (stereo receive audio through to the capture pipe, a burst as raw samples to the
     modulation socket, nothing when the source isn't USB).
  8. The IC-7300's own USB UART (UartPort, --uart): unlinked, the port is a plain wire to
     the radio's SCIF1 socket both ways (no filtering, nothing on the [REMOTE] hub, nothing
     kept while the port is closed); when the radio reports Link to [REMOTE] the port moves
     to the hub, where its own bytes come back to it as on a single wire, and back again.
  9. The sound card's capture is the codec's tap before AF gain (GET /usbaf.pcm) when the
     panel has it, and the speaker (GET /audio.pcm) from one that doesn't.
The real thing (hamlib through the port, FT8 both ways) is usb_link_check.py on a running
emulator. Exits 0 when all pass.
"""

from __future__ import annotations

import io
import os
import socket
import sys
import tempfile
import threading
import time
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent))
import usb_link  # noqa: E402

failures = []


def check(cond, what):
    print(("ok   " if cond else "FAIL ") + what, flush=True)
    if not cond:
        failures.append(what)


class FakeRadio:
    """A CI-V hub with a radio behind it. Answers 03 (14.074 MHz) and 14 0C; a frame that
    arrives within COLLIDE_S of the radio's last answer gets FC and that answer again."""

    COLLIDE_S = 0.02

    def __init__(self):
        self.srv = socket.create_server(("127.0.0.1", 0))
        self.addr = f"127.0.0.1:{self.srv.getsockname()[1]}"
        self.clients: list[socket.socket] = []
        self.last_answer = b""
        self.last_time = 0.0
        self.lock = threading.Lock()
        threading.Thread(target=self._accept, daemon=True).start()

    def _accept(self):
        while True:
            c, _ = self.srv.accept()
            with self.lock:
                self.clients.append(c)
            threading.Thread(target=self._serve, args=(c,), daemon=True).start()

    def broadcast(self, data: bytes) -> None:
        with self.lock:
            for c in self.clients:
                try:
                    c.sendall(data)
                except OSError:
                    pass

    def _serve(self, c):
        buf = bytearray()
        while True:
            try:
                data = c.recv(4096)
            except OSError:
                return
            if not data:
                return
            buf += data
            for f in usb_link.civ_frames(buf):
                self._command(f)

    def _command(self, f: bytes):
        to, frm, body = f[2], f[3], f[4:-1]
        if to != 0x94:
            return
        if self.last_answer and time.monotonic() - self.last_time < self.COLLIDE_S:
            self.broadcast(b"\xfc\xfc\xfc" + self.last_answer)
            self.last_time = time.monotonic()
            return
        if body == b"\x03":
            ans = b"\x03\x00\x40\x07\x14\x00"
        elif body == b"\x14\x0c":
            ans = b"\x14\x0c\x00\x85"
        else:
            ans = b"\xfa"
        self.last_answer = bytes([0xFE, 0xFE, frm, 0x94]) + ans + b"\xfd"
        self.last_time = time.monotonic()
        self.broadcast(self.last_answer)


def read_frames(fd: int, wait: float) -> list[bytes]:
    """Whatever the port delivers within wait seconds, as frames (and FC jams)."""
    os.set_blocking(fd, False)
    buf, t0 = bytearray(), time.monotonic()
    while time.monotonic() - t0 < wait:
        try:
            buf += os.read(fd, 4096)
        except BlockingIOError:
            time.sleep(0.01)
    return list(usb_link.civ_frames(buf, jams=True))


def open_port(link: Path) -> int:
    fd = os.open(link, os.O_RDWR | os.O_NOCTTY)
    time.sleep(0.3)     # let the link notice the program (the hangup clears on its next poll)
    return fd


def test_cat_port(tmp: Path):
    radio = FakeRadio()
    link = tmp / "ic7300-cat"
    port = usb_link.CatPort(radio.addr, link).start()
    time.sleep(0.3)

    # 4 first: frames sent while nobody has the port open must not be waiting for the next
    radio.broadcast(bytes.fromhex("fefe0094000040071400fd"))
    time.sleep(0.3)
    fd = open_port(link)
    check(read_frames(fd, 0.3) == [], "nothing queued from while the port was closed")

    # 1: the answer reaches the program; other traffic on the bus does not
    os.write(fd, bytes.fromhex("fefe94e003fd"))
    time.sleep(0.1)
    radio.broadcast(bytes.fromhex("fefe94e20ffd"))       # another controller
    radio.broadcast(bytes.fromhex("fefee2940f00fd"))                         # the answer to it
    radio.broadcast(bytes.fromhex("fefe0094000040071400fd"))                 # transceive
    got = read_frames(fd, 0.5)
    check(got == [bytes.fromhex("fefee094030040071400fd"),
                  bytes.fromhex("fefe0094000040071400fd")],
          f"the program sees only the radio's answer and broadcast (got {[g.hex() for g in got]})")

    # 2: two commands at once; the guard spaces them so neither collides
    time.sleep(0.2)
    os.write(fd, bytes.fromhex("fefe94e003fdfefe94e0140cfd"))
    got = read_frames(fd, 0.6)
    check(got == [bytes.fromhex("fefee094030040071400fd"),
                  bytes.fromhex("fefee094140c0085fd")],
          f"back-to-back commands each get their own answer (got {[g.hex() for g in got]})")

    # ...and the stand-in really does collide without the guard
    raw = socket.create_connection(usb_link.parse_hostport(radio.addr))
    time.sleep(0.2)
    raw.sendall(bytes.fromhex("fefe94e003fd"))
    time.sleep(0.005)
    raw.sendall(bytes.fromhex("fefe94e0140cfd"))
    time.sleep(0.3)
    raw.settimeout(0.3)
    check(b"\xfc" in raw.recv(4096), "(without the guard the stand-in radio jams)")
    raw.close()

    # 1b: an answer to the program's address that isn't to its question (the panel's own
    # rf_bridge.py polls as E0 too), with nothing asked and while something else is asked
    read_frames(fd, 0.2)        # the jam from the collision above, which the port did see
    radio.broadcast(bytes.fromhex("fefee094040102fd"))
    got = read_frames(fd, 0.3)
    check(got == [], f"an answer nobody on the port asked for is dropped (got {[g.hex() for g in got]})")
    os.write(fd, bytes.fromhex("fefe94e0140cfd"))
    time.sleep(0.005)
    radio.broadcast(bytes.fromhex("fefee094040102fd"))
    got = read_frames(fd, 0.5)
    check(got == [bytes.fromhex("fefee094140c0085fd")],
          f"while waiting on 14 0C, only its answer gets through (got {[g.hex() for g in got]})")

    # 3: a jam reaches the program
    time.sleep(0.2)
    read_frames(fd, 0.1)
    radio.broadcast(b"\xfc\xfc\xfc")
    check(read_frames(fd, 0.3) == [b"\xfc"], "a jam is passed on")

    os.close(fd)
    port.close()
    check(not link.exists(), "the port's name is removed on close")
    return radio


class FakeUart:
    """The emulator's SCIF1 socket: one client, records what arrives, sends what it's told."""

    def __init__(self, path: Path):
        self.srv = socket.socket(socket.AF_UNIX, socket.SOCK_STREAM)
        self.srv.bind(str(path))
        self.srv.listen(1)
        self.path = str(path)
        self.got = bytearray()
        self.conn = None
        threading.Thread(target=self._serve, daemon=True).start()

    def _serve(self):
        while True:
            c, _ = self.srv.accept()
            self.conn = c
            while True:
                try:
                    data = c.recv(4096)
                except OSError:
                    break
                if not data:
                    break
                self.got += data

    def send(self, data: bytes) -> None:
        self.conn.sendall(data)


def test_uart_port(tmp: Path):
    radio = FakeRadio()
    uart = FakeUart(tmp / "usb.sock")
    state = {"linked": False}
    link = tmp / "ic7300-uart"
    port = usb_link.UartPort(uart.path, radio.addr, link, lambda: state["linked"])
    port.POLL_S = 0.1
    port.start()
    time.sleep(0.3)
    hub_ear = socket.create_connection(usb_link.parse_hostport(radio.addr))
    hub_ear.settimeout(0.05)

    # nothing kept from while the port was closed
    uart.send(bytes.fromhex("fefe0094000040071400fd"))
    time.sleep(0.3)
    fd = open_port(link)
    check(read_frames(fd, 0.3) == [], "uart: nothing queued from while the port was closed")

    # a wire both ways: split writes arrive whole and in order, and whatever the radio sends
    # (an echo, an answer to another address) reaches the program unfiltered
    os.write(fd, bytes.fromhex("fefe94"))
    time.sleep(0.05)
    os.write(fd, bytes.fromhex("e003fd"))
    time.sleep(0.3)
    check(bytes(uart.got) == bytes.fromhex("fefe94e003fd"),
          f"uart: the program's bytes reach the radio's UART as sent (got {uart.got.hex()})")
    uart.send(bytes.fromhex("fefe94e003fdfefee094030040071400fdfefee194040102fd"))
    got = read_frames(fd, 0.4)
    check(got == [bytes.fromhex("fefe94e003fd"), bytes.fromhex("fefee094030040071400fd"),
                  bytes.fromhex("fefee194040102fd")],
          f"uart: everything the radio's UART sends reaches the program (got {[g.hex() for g in got]})")
    try:
        heard = hub_ear.recv(4096)
    except socket.timeout:
        heard = b""
    check(heard == b"", f"uart: nothing reaches the [REMOTE] bus while unlinked (got {heard.hex()})")

    # Link to [REMOTE]: the port is on the bus, and hears its own frame as well as the answer
    state["linked"] = True
    time.sleep(0.4)
    uart.got.clear()
    os.write(fd, bytes.fromhex("fefe94e003fd"))
    got = read_frames(fd, 0.5)
    check(got == [bytes.fromhex("fefe94e003fd"), bytes.fromhex("fefee094030040071400fd")],
          f"linked: the program hears its own frame and the radio's answer on the bus "
          f"(got {[g.hex() for g in got]})")
    check(uart.got == b"", "linked: nothing goes to the radio's own UART")

    # and back
    state["linked"] = False
    time.sleep(0.6)
    os.write(fd, bytes.fromhex("fefe94e0140cfd"))
    time.sleep(0.3)
    check(bytes(uart.got) == bytes.fromhex("fefe94e0140cfd"),
          f"unlinked again: back on the radio's UART (got {uart.got.hex()})")

    os.close(fd)
    hub_ear.close()
    port.close()


def test_radio_ask(radio: FakeRadio):
    r = usb_link.Radio(radio.addr)
    # an earlier answer repeated (as after a collision) must not be taken for this one
    radio.last_answer = bytes.fromhex("fefee19426000301fd")
    radio.last_time = time.monotonic() + 0.05     # the next command collides
    check(r.ask(b"\x03") == b"\x00\x40\x07\x14\x00", "Radio.ask skips a repeated answer")
    check(r.ask(b"\x1a\x05\x00\x67", tries=1) is None, "Radio.ask: refused is None")


class Panel(BaseHTTPRequestHandler):
    got: list[bytes] = []
    protocol_version = "HTTP/1.1"

    def log_message(self, *a):
        pass

    def do_POST(self):
        body = bytearray()
        while True:
            n = int(self.rfile.readline().strip() or b"0", 16)
            if n == 0:
                self.rfile.readline()
                break
            body += self.rfile.read(n)
            self.rfile.readline()
        Panel.got.append(bytes(body))
        self.send_response(200)
        self.send_header("Content-Length", "2")
        self.end_headers()
        self.wfile.write(b"{}")


class AudioPanel(BaseHTTPRequestHandler):
    """GET /audio.pcm (the speaker) and, when `usbaf`, GET /usbaf.pcm (the codec's tap): each
    a fixed body that says which it is."""
    usbaf = True
    protocol_version = "HTTP/1.1"

    def log_message(self, *a):
        pass

    def do_GET(self):
        body = {"/audio.pcm": b"speaker!" * 8,
                "/usbaf.pcm": b"usbaf!!!" * 8 if AudioPanel.usbaf else None}.get(self.path)
        if body is None:
            self.send_response(404)
            self.send_header("Content-Length", "0")
            self.end_headers()
            return
        self.send_response(200)
        self.send_header("Content-Length", str(len(body)))
        self.end_headers()
        self.wfile.write(body)


def test_rx_source():
    srv = ThreadingHTTPServer(("127.0.0.1", 0), AudioPanel)
    threading.Thread(target=srv.serve_forever, daemon=True).start()
    rx = usb_link.RxAudio(usb_link.Panel(f"http://127.0.0.1:{srv.server_address[1]}"),
                          "no-such-card")
    for usbaf, want, what in ((True, b"usbaf!!!", "the codec's pre-AF tap"),
                              (False, b"speaker!", "the speaker, from a panel without the tap")):
        AudioPanel.usbaf = usbaf
        read, close = rx._open_source()
        got = read(64)
        close()
        check(got.startswith(want), f"receive audio: {what} (got {got[:8]!r})")
    srv.shutdown()


class Rec:
    """arecord's stand-in: a stdout of the given samples."""

    def __init__(self, pcm: bytes):
        self.stdout = io.BytesIO(pcm)


class Mod:
    def __init__(self, src):
        self.src = src

    def mod_source(self):
        return self.src


def test_tx_gate():
    srv = ThreadingHTTPServer(("127.0.0.1", 0), Panel)
    threading.Thread(target=srv.serve_forever, daemon=True).start()
    panel = usb_link.Panel(f"http://127.0.0.1:{srv.server_address[1]}")
    quiet = bytes(usb_link.CHUNK * 20)
    tone = b"\x00\x10" * (usb_link.CHUNK // 2) * 30
    pcm = quiet + tone + bytes(usb_link.CHUNK * 150)     # 1.5 s of silence ends the burst

    for src, sent in ((("DATA MOD USB", True), True), (("DATA MOD ACC", False), False),
                      (None, False)):
        Panel.got = []
        tx = usb_link.TxAudio(panel, "no-such-card", Mod(src))
        try:
            tx._listen(Rec(pcm))
        except OSError:
            pass            # the stand-in's end of data, as arecord stopping
        time.sleep(0.2)
        name = src[0] if src else "no answer"
        if sent:
            check(len(Panel.got) == 1 and Panel.got[0].startswith(tone)
                  and not Panel.got[0].startswith(b"\x00\x00"),
                  f"{name}: the burst (and not the silence before it) reaches /mic.pcm")
        else:
            check(Panel.got == [], f"{name}: nothing reaches the transmitter")
    srv.shutdown()


class Mod9700:
    """Radio.mod_source with the IC-9700's items, answered by a stub ask()."""

    def __init__(self, data: int, value: int):
        p = usb_link.RADIOS["ic9700"]
        self.r = usb_link.Radio("unused:0", 0xA2, p["mod_items"], p["mod_sources"])
        self.asked = []

        def ask(cmd, timeout=2.0, tries=3):
            self.asked.append(cmd)
            return bytes([data]) if cmd == b"\x1a\x06" else bytes([value])
        self.r.ask = ask

    def mod_source(self):
        return self.r.mod_source()


def test_other_radios(tmp: Path):
    m = Mod9700(1, 3)
    check(m.mod_source() == ("DATA MOD USB", True) and m.asked[-1] == b"\x1a\x05\x01\x16",
          "IC-9700: DATA MOD is 1A 05 0116, and 3 is USB")
    m = Mod9700(0, 4)
    check(m.mod_source() == ("DATA OFF MOD MIC,USB", True) and m.asked[-1] == b"\x1a\x05\x01\x15",
          "IC-9700: DATA OFF MOD is 1A 05 0115, and MIC,USB includes USB")
    check(Mod9700(1, 5).mod_source() == ("DATA MOD LAN", False), "IC-9700: LAN is not USB")

    # Receive: the emulator's stereo stream, through the stand-in card's capture pipe.
    card = usb_link.FifoCard(tmp / "card")
    rx_sock, tx_sock = tmp / "af.sock", tmp / "mod.sock"
    srv = socket.socket(socket.AF_UNIX)
    srv.bind(str(rx_sock))
    srv.listen(1)
    stereo = b"".join(bytes([i & 0xff, 0, 0x80, 0xff]) for i in range(4800))   # L ramp, R -128
    check(card.open_player(2) is None, "stand-in: no reader, so nothing to play into")

    def emulator():
        c, _ = srv.accept()
        c.sendall(stereo)
        time.sleep(0.5)
        c.close()
    threading.Thread(target=emulator, daemon=True).start()
    rx = usb_link.RxAudio(None, card, 2, usb_link.SocketAudio(str(rx_sock), str(tx_sock)))
    got = bytearray()

    def reader():
        with open(card.capture, "rb", buffering=0) as f:
            while len(got) < len(stereo):
                b = f.read(4096)
                if not b:
                    break
                got.extend(b)
    t = threading.Thread(target=reader, daemon=True)
    t.start()
    rx.start()
    t.join(5)
    rx.stop.set()
    check(bytes(got) == stereo, f"stand-in: the emulator's stereo stream reaches the capture "
                                f"pipe unchanged ({len(got)} of {len(stereo)} bytes)")

    # Transmit: a burst played into the playback pipe arrives raw on the modulation socket.
    srv2 = socket.socket(socket.AF_UNIX)
    srv2.bind(str(tx_sock))
    srv2.listen(1)
    srv2.settimeout(0.5)
    quiet = bytes(usb_link.CHUNK * 20)
    tone = b"\x00\x10" * (usb_link.CHUNK // 2) * 30
    for src, sent in ((("DATA MOD USB", True), True), (("DATA MOD ACC", False), False)):
        tx = usb_link.TxAudio(None, card, Mod(src), usb_link.SocketAudio(str(rx_sock), str(tx_sock)))
        tx.start()
        with open(card.playback, "wb") as f:
            f.write(quiet + tone + quiet)
        heard = bytearray()
        try:
            c, _ = srv2.accept()
            c.settimeout(2)
            while True:
                b = c.recv(65536)
                if not b:
                    break
                heard += b
            c.close()
        except OSError:
            pass
        tx.stop.set()
        if sent:
            check(bytes(heard).startswith(tone) and tone in bytes(heard),
                  f"{src[0]}: the burst reaches the modulation socket as raw samples, "
                  f"without the silence before it ({len(heard)} bytes)")
        else:
            check(not heard, f"{src[0]}: nothing reaches the modulation socket")
        time.sleep(1.5)     # let this TxAudio's thread finish with the pipe
    srv.close()
    srv2.close()


def main():
    with tempfile.TemporaryDirectory() as tmp:
        radio = test_cat_port(Path(tmp))
        test_radio_ask(radio)
    with tempfile.TemporaryDirectory() as tmp:
        test_uart_port(Path(tmp))
    test_tx_gate()
    test_rx_source()
    with tempfile.TemporaryDirectory() as tmp:
        test_other_radios(Path(tmp))
    print("PASS" if not failures else f"FAIL: {len(failures)}", flush=True)
    sys.exit(1 if failures else 0)


if __name__ == "__main__":
    main()
