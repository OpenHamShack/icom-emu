#!/usr/bin/env python3
"""Drive the web panel in headless Chromium against a running emulator and check each control's effect.

    webpanel_check.py URL CIV_HOST:PORT [--shots DIR] [--skip rf,power,...]

URL is a webpanel.py started with --audio and --civ-tcp (and --rf off, so the RF picker is
there), e.g. on 127.0.0.1. Every control is used the way a person would, through the page
(pointer drags, holds, clicks; a fake microphone from Chromium), and its effect is read from
the radio, never from the page:
  knobs  AF turned down by dragging: GET /knobs moves and the speaker gets quieter.
         MAIN DIAL dragged clockwise: the frequency (CI-V 03) goes up.
         TWIN PBT turned, MULTI pushed and turned: the screen changes (shots saved).
  ptt    held: /tx says transmitting and the page is red, still so past the lease (the
         page renews it); let go: receive.
  mic    on, PTT held: /txaudio.pcm carries the (fake) microphone, silent without it, and
         Po rises (SSB has no output without a voice).
  rf     a KiwiSDR preset picked: the bridge reports it running; then Off again (short:
         these are other people's receivers).
  power  POWER held until the radio is off; pressed again until it is on.
Exits 0 when all pass. Takes two or three minutes on a loaded host.
"""

from __future__ import annotations

import argparse
import json
import socket
import sys
import time
import urllib.request
from pathlib import Path

import numpy as np

sys.path.insert(0, str(Path(__file__).resolve().parent))
from cdp import Browser  # noqa: E402
from civ_hub import parse_hostport  # noqa: E402

failures = []


def check(cond, what):
    print(("ok   " if cond else "FAIL ") + what, flush=True)
    if not cond:
        failures.append(what)


def get(url, path):
    with urllib.request.urlopen(url + path, timeout=30) as r:
        return json.load(r)


def rms(url, path, seconds=1.5) -> float:
    """RMS of a stream (s16le) over `seconds`, after a short settle."""
    with urllib.request.urlopen(url + path, timeout=10) as r:
        r.read(48000)           # 0.5 s, past whatever was queued
        data = r.read(int(96000 * seconds))
    x = np.frombuffer(data[:len(data) & ~1], "<i2").astype(float)
    return float(np.sqrt(np.mean(x * x))) if len(x) else 0.0


def civ_freq(civ) -> int:
    with socket.create_connection(parse_hostport(civ), timeout=3) as c:
        c.sendall(bytes([0xFE, 0xFE, 0x94, 0xE0, 0x03, 0xFD]))
        buf, t0 = b"", time.monotonic()
        c.settimeout(0.3)
        while time.monotonic() - t0 < 3:
            try:
                buf += c.recv(256)
            except socket.timeout:
                continue
            i = buf.find(bytes([0xFE, 0xFE, 0xE0, 0x94, 0x03]))
            if i >= 0 and len(buf) >= i + 11:
                bcd = buf[i + 5:i + 10]
                return sum(((b >> 4) * 10 + (b & 15)) * 100 ** k for k, b in enumerate(bcd))
    raise RuntimeError("no answer to CI-V 03")


def drag_round(b, sel, degrees, radius=0.8, steps=24):
    """Drag round the centre of an element, clockwise for positive degrees."""
    import math
    cx, cy = b.centre(sel)
    w = b.eval(f"document.querySelector({json.dumps(sel)}).getBoundingClientRect().width")
    r = w / 2 * radius
    pos = lambda a: (cx + r * math.sin(math.radians(a)), cy - r * math.cos(math.radians(a)))
    b.mouse("mousePressed", *pos(0))
    for i in range(1, steps + 1):
        b.mouse("mouseMoved", *pos(degrees * i / steps))
        time.sleep(0.03)
    b.mouse("mouseReleased", *pos(degrees))


def hold(b, sel, seconds, until=None):
    x, y = b.centre(sel)
    b.mouse("mousePressed", x, y)
    t0 = time.time()
    result = None
    while time.time() - t0 < seconds:
        if until and (result := until()):
            break
        time.sleep(0.25)
    b.mouse("mouseReleased", x, y)
    return result


def lcd(b, shots, name):
    if shots:
        b.call("Page.bringToFront")
        data = urllib.request.urlopen(b.url + "screen.png", timeout=10).read()
        (shots / f"lcd-{name}.png").write_bytes(data)
        return data
    return urllib.request.urlopen(b.url + "screen.png", timeout=10).read()


def main():
    ap = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    ap.add_argument("url")
    ap.add_argument("civ")
    ap.add_argument("--shots", type=Path)
    ap.add_argument("--skip", default="")
    ap.add_argument("--kiwi", default="kiwi:44.31.241.13:8073", help="the preset to pick")
    args = ap.parse_args()
    url = args.url.rstrip("/") + "/"
    skip = set(args.skip.split(","))
    if args.shots:
        args.shots.mkdir(parents=True, exist_ok=True)

    with Browser(["--use-fake-device-for-media-stream", "--use-fake-ui-for-media-stream"]) as b:
        b.url = url
        b.viewport(390, 844, mobile=False)
        b.goto(url, 4)

        if "knobs" not in skip:
            b.eval("document.querySelector('#k-af [data-pick=af]').click()")
            loud = rms(url, "audio.pcm")
            af0 = get(url, "knobs")["af"]
            drag_round(b, "#k-af .knob", -120, radius=0.3)      # the inner ring: AF
            time.sleep(1.5)
            af1 = get(url, "knobs")["af"]
            quiet = rms(url, "audio.pcm")
            check(af1 < af0 - 40, f"AF knob dragged down: report byte 0x1e {af0} -> {af1}")
            check(quiet < loud * 0.7, f"AF knob dragged down: speaker RMS {loud:.0f} -> {quiet:.0f}")
            drag_round(b, "#k-af .knob", 120, radius=0.3)
            time.sleep(1)

            f0 = civ_freq(args.civ)
            drag_round(b, "#k-dial .knob", 90)
            time.sleep(1.5)
            f1 = civ_freq(args.civ)
            check(f1 > f0, f"MAIN DIAL dragged clockwise: {f0} -> {f1} Hz")

            before = lcd(b, args.shots, "before-pbt")
            for _ in range(4):
                b.eval("document.querySelectorAll('#k-pbt [data-step]')[1].click()")
                time.sleep(0.3)
            time.sleep(1)
            after = lcd(b, args.shots, "pbt-in-turned")
            check(after != before, "TWIN PBT turned: the screen changed (see lcd-pbt-in-turned.png)")
            hold(b, "[data-key='PBT-CLR']", 1.5)
            time.sleep(1)

            before = lcd(b, args.shots, "before-multi")
            hold(b, "[data-key='MULTI']", 0.3)
            time.sleep(1.5)
            opened = lcd(b, args.shots, "multi-pushed")
            # the multi-function menu opens on RF POWER, at 100% on a fresh radio: turn it down
            for _ in range(3):
                b.eval("document.querySelectorAll('#k-multi [data-step]')[0].click()")
                time.sleep(0.3)
            time.sleep(1.5)
            turned = lcd(b, args.shots, "multi-turned")
            check(opened != before and turned != opened,
                  "MULTI pushed then turned: the menu opened, then the setting moved")
            for _ in range(3):
                b.eval("document.querySelectorAll('#k-multi [data-step]')[1].click()")
                time.sleep(0.3)
            time.sleep(1)
            hold(b, "[data-key='EXIT']", 0.3)
            time.sleep(1)

        if "ptt" not in skip:
            # In SSB with no microphone there is nothing to drive the PA: Po stays 0 W, as on
            # the radio. The mic test below checks Po.
            def keyed():
                m = get(url, "tx")
                return m if m.get("tx") == "1" else None
            x, y = b.centre("#ptt")
            b.mouse("mousePressed", x, y)
            t0, m = time.time(), None
            while time.time() - t0 < 10 and not (m := keyed()):
                time.sleep(0.3)
            time.sleep(1.2)
            red = b.eval("document.body.classList.contains('tx') && document.getElementById('s-tx').textContent")
            if args.shots:
                b.screenshot(str(args.shots / "phone-tx.png"))
            check(m is not None, f"PTT held: transmitting, {m and m['po']} out")
            check(red == "TX", "PTT held: the page shows TX in red")
            time.sleep(4)       # longer than the lease: the page's renewals must keep it up
            check(get(url, "tx").get("tx") == "1", "PTT held 5 s: still transmitting (lease renewed)")
            b.mouse("mouseReleased", x, y)
            time.sleep(2)
            check(get(url, "tx").get("tx") == "0", "PTT let go: back to receive")

        if "mic" not in skip:
            b.eval("document.getElementById('mic').click()")
            time.sleep(2)
            on = b.eval("document.getElementById('mic').getAttribute('aria-pressed')")
            check(on == "true", "mic: on (Chromium's fake microphone)")
            x, y = b.centre("#ptt")
            b.mouse("mousePressed", x, y)
            time.sleep(2)
            with_mic = rms(url, "txaudio.pcm", 3)
            # Chromium's fake microphone beeps for a moment each second: sample across that
            po = 0.0
            for _ in range(12):
                po = max(po, float(get(url, "tx")["po"].rstrip("W")))
                time.sleep(0.25)
            if args.shots:
                b.screenshot(str(args.shots / "phone-tx-mic.png"))
            b.mouse("mouseReleased", x, y)
            time.sleep(1)
            b.eval("document.getElementById('mic').click()")
            time.sleep(2)
            b.mouse("mousePressed", x, y)
            time.sleep(2)
            without = rms(url, "txaudio.pcm", 3)
            b.mouse("mouseReleased", x, y)
            time.sleep(1.5)
            check(with_mic > 100 and with_mic > 5 * without,
                  f"mic: TX audio RMS {with_mic:.0f} with the mic, {without:.0f} without")
            check(po > 0, f"mic: the voice drives the PA, Po {po} W")

        if "rf" not in skip:
            b.eval(f"(()=>{{const s=document.getElementById('rfsel');s.value={json.dumps(args.kiwi)};"
                   "s.dispatchEvent(new Event('change'))})()")
            t0, st = time.time(), {}
            while time.time() - t0 < 30:
                st = get(url, "rf")
                if st.get("source") == args.kiwi and st.get("state") == "running" and st.get("level_dbm") is not None:
                    break
                time.sleep(1)
            chip = b.eval("document.getElementById('s-rf').textContent")
            if args.shots:
                b.screenshot(str(args.shots / "phone-rf.png"), full_page=True)
            check(st.get("state") == "running" and st.get("level_dbm") is not None, f"RF: KiwiSDR picked: {st.get('state')}, {st.get('receiver')}, "
                  f"{st.get('level_dbm')} dBm; bar says '{chip}'")
            b.eval("(()=>{const s=document.getElementById('rfsel');s.value='off';s.dispatchEvent(new Event('change'))})()")
            time.sleep(3)
            check(get(url, "rf").get("source") == "off", "RF: back to Off")

        if "power" not in skip:
            off = hold(b, "#power", 20, until=lambda: not get(url, "power")["on"])
            time.sleep(6)       # the shutdown runs on after the LED goes out
            shown = b.eval("!document.getElementById('lcdoff').hidden")
            if args.shots:
                b.screenshot(str(args.shots / "phone-off.png"))
            check(bool(off) and not get(url, "power")["on"], "POWER held: the radio switched off")
            check(shown, "POWER off: the page says so over the dark screen")
            for _ in range(3):
                hold(b, "#power", 1.2)
                t0 = time.time()
                while time.time() - t0 < 20 and not get(url, "power")["on"]:
                    time.sleep(0.5)
                if get(url, "power")["on"]:
                    break
            check(get(url, "power")["on"], "POWER pressed: the radio switched on")

    print("PASS" if not failures else f"FAIL: {len(failures)} check(s)")
    sys.exit(1 if failures else 0)


if __name__ == "__main__":
    main()
