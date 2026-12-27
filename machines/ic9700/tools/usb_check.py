#!/usr/bin/env python3
"""The emulated IC-9700 through its virtual USB port, checked with the ham software itself.

    panel.py serve --usb [--usb-stand-in DIR] ...        # the radio, its USB side up
    usb_check.py --panel RUN/ctl.sock (--card IC9700 | --stand-in DIR) [--keep DIR]

The IC-9700 counterpart of machines/ic7300/tools/usb_link_check.py, and built from its
pieces. Everything a program would use goes through what a program on a real radio's USB
port would use: hamlib's IC-9700 driver (rigctl -m 3081) on the serial port for CAT, and the
sound card for audio. The panel's control socket is used only for what stands in for the
world outside the radio: the signal on the air (the audio peer's main-file / sub-file) and
the transmitter's output (tx-file).
  1. CAT: 144.174 MHz USB-D on MAIN and 435.100 MHz FM on SUB, read back; split on and off;
     satellite mode on and off; PTT reads as receive.
  2. Receive: one ft8sim message on MAIN and another on SUB, decoded with jt9 -8 from the
     card's capture side: MAIN's only from the left channel and SUB's only from the right,
     as the real radio's codec carries them.
  3. Transmit (the emulator only; nothing can reach an antenna): DATA MOD set to USB over
     the port, PTT on over CAT, an ft8sim message ("CQ K1ABC FN42", 1500 Hz, -10 dBFS)
     played into the card; the radio's TX audio (tx-file) must decode back to it.
  4. Nothing reaches the transmitter with DATA MOD = ACC, nor with DATA MOD = USB while
     the radio is receiving. DATA MOD, PTT and the stimulus files are put back however it
     ends.
With --stand-in, the card is the named pipes usb_link.py --stand-in makes (DIR/capture,
DIR/playback): they move audio at the emulator's pace, so this passes on an emulator that
runs slower than real time, which a sound card cannot. --card names a real snd-aloop card
and needs the emulator at real time. Exits 0 when all pass.
"""

from __future__ import annotations

import argparse
import os
import re
import socket
import subprocess
import sys
import tempfile
import threading
import time
import wave
from pathlib import Path

import numpy as np

HERE = Path(__file__).resolve().parent
sys.path.insert(0, str(HERE.parents[1] / "ic7300/tools"))
import usb_link_check as base  # noqa: E402
from usb_link_check import check, decode, failures, write_wav  # noqa: E402

RADIO = 0xA2
MODEL = "3081"                      # hamlib's IC-9700 (rigctl -l)
RATE = 48000
DATA_MOD = b"\x1a\x05\x01\x16"      # usb_link.RADIOS["ic9700"]: 3 = USB, 1 = ACC
RX_MAIN = "CQ G4ABC IO91"
RX_SUB = "CQ DL1XYZ JO62"
TX_MESSAGE = "CQ K1ABC FN42"


def rigctl(link: str, *cmd: str) -> list[str]:
    # an IC-9700 answer takes 0.3 s or more of wall time on a slow emulator; hamlib retries
    return base.rigctl(link, *cmd, model=MODEL, timeout=120)


class Panel:
    """panel.py's control socket: QOM on the audio peer, and the radio's own TX state."""

    def __init__(self, path: str):
        self.path = path

    def send(self, line: str) -> str:
        with socket.socket(socket.AF_UNIX) as s:
            s.connect(self.path)
            f = s.makefile("rw")
            f.write(line + "\n")
            f.flush()
            return f.readline().strip()

    def qom_set(self, prop: str, value: str) -> None:
        reply = self.send(f"hmp qom-set /machine/audio {prop} {value}")
        if reply.strip() not in ("ok", "ok "):
            raise RuntimeError(f"qom-set {prop}: {reply}")

    def qom_get(self, prop: str) -> str:
        return re.sub(r"^ok\s*", "", self.send(f"hmp qom-get /machine/audio {prop}")).strip('" ')

    def vms(self) -> int:
        """The radio's clock: emulated ms since boot (the front unit's status)."""
        m = re.search(r"vms=(\d+)", self.send("status"))
        return int(m.group(1)) if m else 0

    def wait_transmitting(self, on: bool, timeout: float = 60) -> bool:
        t0 = time.monotonic()
        while time.monotonic() - t0 < timeout:
            if (self.qom_get("transmitting") == "true") == on:
                return True
            time.sleep(0.5)
        return False


class Capture(threading.Thread):
    """The card's capture side, read continuously: stereo s16le at 48 kHz (L MAIN, R SUB)."""

    def __init__(self, card: str | None, stand_in: Path | None):
        super().__init__(daemon=True)
        self.data = bytearray()
        self.lock = threading.Lock()
        if stand_in:
            self.f = open(stand_in / "capture", "rb", buffering=0)
            self.proc = None
        else:
            self.proc = subprocess.Popen(["arecord", "-q", "-D", f"plughw:CARD={card},DEV=1",
                                          "-t", "raw", "-f", "S16_LE", "-r", str(RATE), "-c", "2"],
                                         stdout=subprocess.PIPE, stderr=subprocess.DEVNULL)
            self.f = self.proc.stdout
        self.done = threading.Event()

    def run(self):
        while not self.done.is_set():
            b = self.f.read(19200)
            if not b:
                break
            with self.lock:
                self.data += b

    def frames(self) -> int:
        with self.lock:
            return len(self.data) // 4

    def take(self, start: int, n: int) -> np.ndarray:
        with self.lock:
            b = bytes(self.data[start * 4:(start + n) * 4])
        return np.frombuffer(b, "<i2").reshape(-1, 2).astype(float)

    def close(self):
        self.done.set()
        if self.proc:
            self.proc.terminate()
        try:
            self.f.close()
        except OSError:
            pass


def ft8(work: Path, msg: str, f0: int, snr: int, name: str) -> Path:
    """ft8sim's 15 s, 12 kHz file for msg (signal 0.5 s in), renamed to name."""
    for p in work.glob("000000_*.wav"):
        p.unlink()
    subprocess.run(["ft8sim", msg, str(f0), "0", "0", "0", "1", str(snr)], cwd=work,
                   capture_output=True, check=True)
    out = work / name
    (work / "000000_000001.wav").rename(out)
    return out


def to_12k(y: np.ndarray) -> np.ndarray:
    k = np.arange(-128, 129)
    return np.convolve(y, np.sinc(k / 4) / 4 * np.hamming(len(k)), "same")[::4]


def wav_samples(path: Path) -> np.ndarray:
    with wave.open(str(path)) as w:
        return np.frombuffer(w.readframes(w.getnframes()), "<i2").astype(float)


def check_cat(link: str) -> None:
    rigctl(link, "V", "Main", "F", "144174000", "M", "PKTUSB", "3000")
    got = rigctl(link, "V", "Main", "f", "m")
    check(got[:2] == ["144174000", "PKTUSB"], f"CAT: MAIN tuned to 144.174 MHz USB-D over the "
                                              f"serial port (reads back {got[:2]})")
    rigctl(link, "V", "Sub", "F", "435100000", "M", "FM", "15000")
    got = rigctl(link, "V", "Sub", "f", "m")
    check(got[:2] == ["435100000", "FM"], f"CAT: SUB tuned to 435.100 MHz FM (reads back {got[:2]})")
    rigctl(link, "V", "Main")
    got = rigctl(link, "S", "1", "VFOB", "s")
    check(got[:1] == ["1"], f"CAT: split on (reads back {got})")
    got = rigctl(link, "S", "0", "VFOA", "s")
    check(got[:1] == ["0"], f"CAT: split off (reads back {got})")
    got = rigctl(link, "U", "SATMODE", "1", "u", "SATMODE")
    check(got[:1] == ["1"], f"CAT: satellite mode on (reads back {got})")
    got = rigctl(link, "U", "SATMODE", "0", "u", "SATMODE")
    check(got[:1] == ["0"], f"CAT: satellite mode off (reads back {got})")
    # satellite mode puts MAIN on the uplink band's defaults; tune back for the FT8 checks
    rigctl(link, "V", "Main", "F", "144174000", "M", "PKTUSB", "3000")
    got = rigctl(link, "V", "Main", "f", "m", "t")
    check(got[:3] == ["144174000", "PKTUSB", "0"], f"CAT: MAIN back on 144.174 USB-D, PTT reads "
                                                   f"as receive ({got[:3]})")


def check_receive(panel: Panel, cap: Capture, work: Path) -> None:
    main = ft8(work, RX_MAIN, 1200, -8, "rx_main_src.wav")
    sub = ft8(work, RX_SUB, 1700, -8, "rx_sub_src.wav")
    # Both start "now" in emulated time; what is already queued in the stream comes first,
    # so the signal lands a little later than 0.5 s into the recording (a DT jt9 takes).
    t0 = cap.frames()
    panel.qom_set("sub-file", f"{sub}")
    panel.qom_set("main-file", f"{main}")
    n = 15 * RATE + RATE // 2
    deadline = time.monotonic() + 600
    while cap.frames() < t0 + n and time.monotonic() < deadline:
        time.sleep(1)
    x = cap.take(t0, n)
    check(len(x) == n, f"receive: {len(x) / RATE:.1f} s of stereo audio from the card's capture side")
    heard = {}
    for ch, side in ((0, "left"), (1, "right")):
        y = to_12k(x[:, ch])[:15 * 12000]
        wav = work / f"rx_000000_00001{ch}.wav"
        write_wav(wav, y * 0.5, 12000)
        heard[side] = decode(wav)
        print(f"     {side}: {heard[side]}", flush=True)
    check(RX_MAIN in heard["left"] and RX_SUB not in heard["left"],
          "receive: MAIN's FT8 decodes from the left channel only")
    check(RX_SUB in heard["right"] and RX_MAIN not in heard["right"],
          "receive: SUB's FT8 decodes from the right channel only")
    panel.qom_set("main-file", "none")
    panel.qom_set("sub-file", "none")


def play(card: str | None, stand_in: Path | None, x48: np.ndarray) -> None:
    """Play mono 48 kHz samples into the card's playback side, as a program would."""
    pcm = np.clip(x48, -32767, 32767).astype("<i2").tobytes()
    if stand_in:
        with open(stand_in / "playback", "wb") as f:     # blocks at the emulator's pace
            f.write(pcm)
        return
    subprocess.run(["aplay", "-q", "-D", f"plughw:CARD={card},DEV=1", "-t", "raw", "-f",
                    "S16_LE", "-r", str(RATE), "-c", "1"], input=pcm, check=True)


def transmit(link: str, panel: Panel, card, stand_in, x48: np.ndarray, wav: Path,
             ptt: bool = True) -> np.ndarray:
    """Record the radio's TX audio to wav while x48 is played (under CAT PTT if ptt)."""
    panel.qom_set("tx-file", str(wav))
    try:
        if ptt:
            check(rigctl(link, "T", "1", "t")[-1:] == ["1"], "transmit: PTT on over CAT")
            check(panel.wait_transmitting(True), "transmit: the radio is transmitting")
        start = panel.vms()
        play(card, stand_in, x48)
        # The emulator takes one sample per emulated sample, so all of it has gone through
        # once the radio's clock has run the audio's length; what usb_link, the socket and
        # the codec's FIFO still held is then done too. 3 s more for usb_link's burst logic.
        end = start + len(x48) * 1000 // RATE + 3000
        while panel.vms() < end:
            time.sleep(0.5)
    finally:
        if ptt:
            rigctl(link, "T", "0")
            panel.wait_transmitting(False)
        panel.qom_set("tx-file", "none")
    return wav_samples(wav)


def check_transmit(link: str, panel: Panel, card, stand_in, work: Path) -> None:
    x = wav_samples(ft8(work, TX_MESSAGE, 1500, 99, "tx_src.wav"))
    x *= 10 ** (-10 / 20) * 32767 / max(abs(x).max(), 1)     # WSJT-X's Pwr at -10 dBFS
    x48 = np.repeat(x, 4)                                     # 12 -> 48 kHz (the codec's rate)
    x48 = np.convolve(x48, np.ones(4) / 4, "same")
    port = base.Port(link, RADIO)
    was = port.ask(DATA_MOD)
    try:
        check(was is not None, f"DATA MOD read over the serial port ({was.hex() if was else None})")
        check(port.ask(DATA_MOD + b"\x03") == b"\xfb", "DATA MOD set to USB over the serial port")
        y = transmit(link, panel, card, stand_in, x48, work / "tx_heard48.wav")
        on = np.flatnonzero(abs(y) > 100)
        heard = []
        if len(on):
            y = to_12k(y[max(on[0] - 24000, 0):][:15 * RATE])
            y = np.pad(y, (0, max(0, 180000 - len(y))))
            write_wav(work / "tx_000000_000000.wav", y * 20000 / max(abs(y).max(), 1), 12000)
            heard = decode(work / "tx_000000_000000.wav")
        check(TX_MESSAGE in heard, f"transmit: the radio's TX audio decodes as {heard}")

        short = x48[:RATE * 4]
        y = transmit(link, panel, card, stand_in, short, work / "tx_rx48.wav", ptt=False)
        peak = int(abs(y).max()) if len(y) else 0
        check(peak < 100, f"DATA MOD USB but receiving: nothing reaches the transmitter "
                          f"(TX audio peak {peak})")

        check(port.ask(DATA_MOD + b"\x01") == b"\xfb", "DATA MOD set to ACC")
        y = transmit(link, panel, card, stand_in, short, work / "tx_acc48.wav")
        peak = int(abs(y).max()) if len(y) else 0
        check(peak < 100, f"DATA MOD ACC: the card's audio doesn't reach the transmitter "
                          f"(TX audio peak {peak})")
    finally:
        rigctl(link, "T", "0")
        if was and len(was) == 1:
            port.ask(DATA_MOD + was)
        port.close()


def main():
    ap = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    ap.add_argument("--panel", required=True, help="panel.py's control socket (RUN/ctl.sock)")
    ap.add_argument("--link", default=None, help="the serial port (default "
                    "$XDG_RUNTIME_DIR/icom-emu/ic9700-cat)")
    g = ap.add_mutually_exclusive_group(required=True)
    g.add_argument("--card", help="the snd-aloop card (IC9700); the emulator must keep real time")
    g.add_argument("--stand-in", help="the directory of usb_link.py --stand-in's pipes")
    ap.add_argument("--skip", default="", help="comma list of cat,rx,tx to leave out")
    ap.add_argument("--keep", help="keep the recordings in this directory")
    args = ap.parse_args()
    if args.card and args.card.upper() == "IC7300":
        ap.error("IC7300 is the IC-7300 emulator's card; this checks the IC-9700's")
    run = os.environ.get("XDG_RUNTIME_DIR") or f"/run/user/{os.getuid()}"
    link = args.link or f"{run}/icom-emu/ic9700-cat"
    stand_in = Path(args.stand_in) if args.stand_in else None
    panel = Panel(args.panel)
    skip = set(filter(None, args.skip.split(",")))

    if args.keep:
        Path(args.keep).mkdir(parents=True, exist_ok=True)
    with tempfile.TemporaryDirectory(dir=args.keep) as tmp:
        work = Path(args.keep or tmp)
        if "cat" not in skip:
            check_cat(link)
        else:
            rigctl(link, "V", "Main", "F", "144174000", "M", "PKTUSB", "3000")
        if "rx" not in skip:
            cap = Capture(args.card, stand_in)
            cap.start()
            try:
                check_receive(panel, cap, work)
            finally:
                cap.close()
        if "tx" not in skip:
            check_transmit(link, panel, args.card, stand_in, work)
    print("PASS" if not failures else f"FAIL: {len(failures)}", flush=True)
    sys.exit(1 if failures else 0)


if __name__ == "__main__":
    main()
