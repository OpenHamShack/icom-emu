#!/usr/bin/env python3
"""The emulated IC-7300 through its virtual USB port, checked with the ham software itself.

    usb_link_check.py --panel http://127.0.0.1:8817 [--slots 2] [--tx] [--keep DIR]

Needs a running webpanel.py (--audio, and --rf kiwi:... for real signals) with usb_link.py
joined to it (webpanel.py --usb does both), and hamlib's rigctl and WSJT-X's jt9/ft8sim on
the host. Everything goes through what a program on a real radio's USB port would use: the
serial port for CAT and the sound card for audio; the panel is read only for what a real
radio would show on its own meters.
  1. CAT: rigctl tunes 14.074 MHz USB-D (PKTUSB) through the serial port and reads it back.
  2. Receive: --slots FT8 periods recorded from the card's capture side at 12 kHz, as WSJT-X
     records them, and decoded with jt9 -8. Passes on at least one decode.
  3. Transmit (--tx; the emulator only, nothing can reach an antenna): with DATA MOD set to
     USB, PTT on over CAT, an FT8 signal from ft8sim ("CQ K1ABC FN42", 1500 Hz, at a WSJT-X
     like -10 dBFS) played into the card; the radio's TX audio (GET /txaudio.pcm) must
     decode back to the message and Po must rise. Then with DATA MOD set to ACC the same
     audio must not reach the transmitter. DATA MOD and PTT are put back however it ends.
Exits 0 when all pass.
"""

from __future__ import annotations

import argparse
import json
import os
import subprocess
import sys
import tempfile
import threading
import time
import urllib.request
import wave
from pathlib import Path

import numpy as np

sys.path.insert(0, str(Path(__file__).resolve().parent))
from usb_link import RADIO, civ_frames  # noqa: E402

TX_MESSAGE = "CQ K1ABC FN42"
failures = []


def check(cond, what):
    print(("ok   " if cond else "FAIL ") + what, flush=True)
    if not cond:
        failures.append(what)


def rigctl(link: str, *cmd: str, model: str = "3073", timeout: float = 30) -> list[str]:
    out = subprocess.run(["rigctl", "-m", model, "-r", link, *cmd], capture_output=True,
                         text=True, timeout=timeout)
    return out.stdout.split()


class Port:
    """Raw CI-V through the serial port, for the menu settings hamlib has no verb for."""

    def __init__(self, link: str, radio: int = RADIO):
        self.fd = os.open(link, os.O_RDWR | os.O_NOCTTY | os.O_NONBLOCK)
        self.radio = radio

    def ask(self, cmd: bytes, timeout=2.0) -> bytes | None:
        os.write(self.fd, bytes([0xFE, 0xFE, self.radio, 0xE0]) + cmd + b"\xfd")
        buf, t0 = bytearray(), time.monotonic()
        while time.monotonic() - t0 < timeout:
            try:
                buf += os.read(self.fd, 256)
            except BlockingIOError:
                time.sleep(0.02)
                continue
            for f in civ_frames(buf):
                body = f[4:-1]
                if body in (b"\xfb", b"\xfa"):
                    return body
                if body.startswith(cmd):
                    return body[len(cmd):]
        return None

    def close(self):
        os.close(self.fd)


DATA_MOD = b"\x1a\x05\x00\x67"


def decode(wav: Path) -> list[str]:
    out = subprocess.run(["jt9", "-8", "-d", "3", wav.name], cwd=wav.parent,
                         capture_output=True, text=True, timeout=120)
    return [ln.split("~", 1)[1].strip() for ln in out.stdout.splitlines() if "~" in ln]


def write_wav(path: Path, samples: np.ndarray, rate: int) -> None:
    with wave.open(str(path), "wb") as w:
        w.setnchannels(1)
        w.setsampwidth(2)
        w.setframerate(rate)
        w.writeframes(np.clip(samples, -32767, 32767).astype("<i2").tobytes())


def record(card: str, stand_in: Path | None, seconds: float, wav: Path) -> None:
    """The card's capture side at 12 kHz, as WSJT-X records it."""
    if not stand_in:
        subprocess.run(["arecord", "-q", "-D", f"plughw:CARD={card},DEV=1", "-f", "S16_LE",
                        "-r", "12000", "-c", "1", "-d", str(int(seconds)), str(wav)], check=True)
        return
    # the stand-in's capture pipe carries the card's 48 kHz; every 4th sample of a low-passed
    # copy, as transmit() below reads the TX audio
    want = int(seconds * 48000) * 2
    data = bytearray()
    with open(stand_in / "capture", "rb") as f:
        while len(data) < want:
            chunk = f.read(want - len(data))
            if not chunk:
                break
            data += chunk
    y = np.frombuffer(bytes(data[:len(data) & ~1]), "<i2").astype(float)
    k = np.arange(-128, 129)
    write_wav(wav, np.convolve(y, np.sinc(k / 4) / 4 * np.hamming(len(k)), "same")[::4], 12000)


def play(card: str, stand_in: Path | None, wav: Path, seconds: float) -> None:
    """A 12 kHz WAV into the card's playback side."""
    if not stand_in:
        subprocess.run(["aplay", "-q", "-D", f"plughw:CARD={card},DEV=1", str(wav)],
                       check=True, timeout=seconds + 10)
        return
    with wave.open(str(wav)) as w:
        x = np.frombuffer(w.readframes(w.getnframes()), "<i2")
    # 12 kHz -> 48 kHz by repeating each sample: the radio's band-pass takes out the images
    with open(stand_in / "playback", "wb") as f:
        f.write(np.repeat(x, 4).astype("<i2").tobytes())


def check_receive(card: str, slots: int, work: Path, stand_in: Path | None = None) -> None:
    total = 0
    for n in range(slots):
        time.sleep(15 - time.time() % 15)       # FT8 periods start at :00 :15 :30 :45
        # named as WSJT-X names its recordings; jt9 takes the period's time from the name
        wav = work / time.strftime("rx_%y%m%d_%H%M%S.wav", time.gmtime(round(time.time())))
        record(card, stand_in, 15, wav)
        msgs = decode(wav)
        total += len(msgs)
        print(f"     slot {wav.stem}: {len(msgs)} decodes", flush=True)
        for m in msgs:
            print(f"       {m}", flush=True)
    check(total > 0, f"receive: {total} FT8 decodes in {slots} slot(s) from the sound card")


class TxCapture(threading.Thread):
    """GET /txaudio.pcm into memory, and the peak Po from GET /tx, while it runs."""

    def __init__(self, panel: str):
        super().__init__(daemon=True)
        self.panel = panel
        self.data = bytearray()
        self.po_max = 0.0
        self.done = threading.Event()

    def run(self):
        threading.Thread(target=self._meters, daemon=True).start()
        with urllib.request.urlopen(self.panel + "/txaudio.pcm", timeout=10) as r:
            while not self.done.is_set():
                self.data += r.read1(4800) if hasattr(r, "read1") else r.read(4800)

    def _meters(self):
        while not self.done.is_set():
            try:
                with urllib.request.urlopen(self.panel + "/tx", timeout=5) as r:
                    po = float(json.load(r).get("po", "0W").rstrip("W"))
                self.po_max = max(self.po_max, po)
            except (OSError, ValueError):
                pass
            time.sleep(0.5)


def transmit(link: str, panel: str, card: str, wav: Path, seconds: float,
             stand_in: Path | None = None) -> TxCapture:
    cap = TxCapture(panel)
    cap.start()
    time.sleep(1)
    try:
        check(rigctl(link, "T", "1", "t") == ["1"], "transmit: PTT on over CAT")
        play(card, stand_in, wav, seconds)
        time.sleep(1.5)
    finally:
        rigctl(link, "T", "0")
        time.sleep(0.5)
        cap.done.set()
    return cap


def check_transmit(link: str, panel: str, card: str, work: Path,
                   stand_in: Path | None = None) -> None:
    subprocess.run(["ft8sim", TX_MESSAGE, "1500", "0", "0", "0", "1", "99"], cwd=work,
                   capture_output=True, check=True)
    with wave.open(str(work / "000000_000001.wav")) as w:
        x = np.frombuffer(w.readframes(w.getnframes()), "<i2").astype(float)
    # WSJT-X plays at its Pwr slider's level; -10 dBFS is a usual setting
    x *= 10 ** (-10 / 20) * 32767 / max(abs(x).max(), 1)
    tx_wav = work / "tx_ft8.wav"
    write_wav(tx_wav, x, 12000)

    port = Port(link)
    was = port.ask(DATA_MOD)
    try:
        check(was is not None, f"DATA MOD read over the serial port ({was.hex() if was else None})")
        check(port.ask(DATA_MOD + b"\x03") == b"\xfb", "DATA MOD set to USB over the serial port")
        cap = transmit(link, panel, card, tx_wav, 15, stand_in)
        y = np.frombuffer(bytes(cap.data[:len(cap.data) & ~1]), "<i2").astype(float)
        check(cap.po_max > 1, f"transmit: Po rose to {cap.po_max:.1f} W")
        # what the radio put out, from just before the signal, at 12 kHz for jt9
        on = np.flatnonzero(abs(y) > 100)
        heard = []
        if len(on):
            y = y[max(on[0] - 24000, 0):][:15 * 48000]
            k = np.arange(-128, 129)
            y = np.convolve(y, np.sinc(k / 4) / 4 * np.hamming(len(k)), "same")[::4]
            y = np.pad(y, (0, max(0, 180000 - len(y))))
            write_wav(work / "tx_heard.wav", y * 20000 / max(abs(y).max(), 1), 12000)
            heard = decode(work / "tx_heard.wav")
        check(TX_MESSAGE in heard, f"transmit: the radio's TX audio decodes as {heard}")

        check(port.ask(DATA_MOD + b"\x01") == b"\xfb", "DATA MOD set to ACC")
        short = work / "tx_short.wav"
        write_wav(short, x[:12000 * 4], 12000)
        cap = transmit(link, panel, card, short, 4, stand_in)
        y = np.frombuffer(bytes(cap.data[:len(cap.data) & ~1]), "<i2")
        peak = int(abs(y.astype(int)).max()) if len(y) else 0
        check(peak < 100, f"DATA MOD ACC: the card's audio doesn't reach the transmitter "
                          f"(TX audio peak {peak})")
    finally:
        if was and len(was) == 1:
            port.ask(DATA_MOD + was)
        port.close()


def main():
    ap = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    ap.add_argument("--panel", required=True, help="webpanel.py's URL")
    ap.add_argument("--link", default=None, help="the serial port (default "
                    "$XDG_RUNTIME_DIR/icom-emu/ic7300-cat)")
    ap.add_argument("--card", default="IC7300")
    ap.add_argument("--stand-in", metavar="DIR", type=Path, help="usb_link.py's stand-in "
                    "pipes instead of the sound card (webpanel.py --usb-stand-in DIR)")
    ap.add_argument("--slots", type=int, default=2, help="FT8 periods to record (0: skip)")
    ap.add_argument("--tx", action="store_true", help="also check the transmit path")
    ap.add_argument("--keep", help="keep the recordings in this directory")
    args = ap.parse_args()
    run = os.environ.get("XDG_RUNTIME_DIR") or f"/run/user/{os.getuid()}"
    link = args.link or f"{run}/icom-emu/ic7300-cat"
    panel = args.panel.rstrip("/")

    if args.keep:
        Path(args.keep).mkdir(parents=True, exist_ok=True)
    with tempfile.TemporaryDirectory(dir=args.keep) as tmp:
        work = Path(args.keep or tmp)
        rigctl(link, "F", "14074000", "M", "PKTUSB", "3000")
        got = rigctl(link, "f", "m")
        check(got[:2] == ["14074000", "PKTUSB"], f"CAT: tuned 14.074 MHz USB-D over the serial "
                                                f"port (reads back {got})")
        check(rigctl(link, "t") == ["0"], "CAT: PTT reads as receive")
        if args.slots:
            check_receive(args.card, args.slots, work, args.stand_in)
        if args.tx:
            check_transmit(link, panel, args.card, work, args.stand_in)
    print("PASS" if not failures else f"FAIL: {len(failures)}", flush=True)
    sys.exit(1 if failures else 0)


if __name__ == "__main__":
    main()
