#!/usr/bin/env python3
r"""Emulator test for hb/tx.h, the SDK's transmit path, and each of its interlocks.

Builds the loader firmware, TXTONE.BIN (this example) and TXCRASH.BIN (a deliberately faulting
app, sdk/loader/test_apps/txcrash), boots the emulator with the transmitter's audio output
(the dsp's "txaudio", what the radio would modulate) on a socket, tunes 14.0745 MHz USB over
CI-V, and drives the app from the touch screen as an operator would. What it checks, all from
the outside (the PA model's meters and the modulator's audio) as well as the loader's state:

  load      nothing keys while the app loads and sits there (no TX at load time)
  arming    a transmission asked for before arming is refused and never keys; ARM raises
            the radio's own YES/NO popup over a hidden canvas; NO leaves it disarmed; YES arms
  tone      1 TONE keys the radio, Po near the app's 10 % ceiling, the modulator carrying
            1500 Hz (FFT), for the 3 s the app asked; 2 TONE carries 700 and 1900 Hz;
            RF POWER is back to the operator's setting afterwards
  duration  LONG (audio without end) is ended by the loader at its 4 s limit
  watchdog  STALL (1 s of audio, then none) is ended ~0.5 s after the audio ran out
  key       a front-panel key ends a transmission at once
  touch     so does a touch
  power     with RF POWER at 5 %, below the app's 10 %, the radio sends 5 %, not 10
  band edge at 14.400 MHz (outside 20 m) the firmware refuses, and the app hears why
  mode      in USB-D the loader refuses before asking the firmware
  exit      X ends the app; the consent goes with it
  crash     TXCRASH faults while on air: the radio unkeys, keeps running, says so

    python3 sdk/examples/tx-tone/test_emu.py [--shots DIR]

Transmit: the emulated radio only. Nothing radiates. Exits non-zero on the first failed check.
"""

from __future__ import annotations

import argparse
import os
import socket
import struct
import subprocess
import sys
import threading
import time
from pathlib import Path

import numpy as np

HERE = Path(__file__).resolve().parent
REPO = HERE.parents[2]
sys.path.insert(0, str(REPO / "sdk" / "loader"))
sys.path.insert(0, str(REPO / "machines" / "ic7300" / "tools"))
import test_emu as lt  # noqa: E402  (the loader test's Emu/nm/check helpers)
from fpctl_check import Civ  # noqa: E402
from qemu_launch import free_tcp_port  # noqa: E402

SCRATCH = REPO / "scratch" / "homebrew" / "txtone"
CRASH_SRC = REPO / "sdk" / "loader" / "test_apps" / "txcrash"
check = lt.check

BUTTON = {"1 TONE": (86, 88), "2 TONE": (240, 88), "LONG": (394, 88), "STALL": (86, 156),
          "ARM": (240, 156), "X": (456, 24)}
YES, NO = (232, 192), (357, 192)        # the two-button popup's buttons (left, right)
ARM_ITEM = lt.PROFILE.value("FW_DIALOG_ITEM_ARM")
OK_ITEM = lt.PROFILE.value("FW_DIALOG_ITEM_OK")
# hb/tx.h
OK, DECLINED, NOT_ARMED, MODE, REFUSED = 0, -1, -2, -4, -6
END_APP, END_DURATION, END_WATCHDOG, END_KEY, END_TOUCH, END_FIRMWARE, END_REFUSED = 1, 2, 3, 4, 5, 6, 7
IDLE, ON = 0, 3
RF_POWER_NOW = lt.PROFILE.addr("fw_rf_power_now")
SLOT8_PATH = lt.PROFILE.addr("fw_voice_tx_paths") + 7 * 32


def sh(*cmd, **kw):
    subprocess.run([str(c) for c in cmd], check=True, **kw)


def build() -> tuple[Path, Path]:
    SCRATCH.mkdir(parents=True, exist_ok=True)
    if not (REPO / "machines/ic7300/riic2_eeprom.img").exists():     # a fresh tree (the build host)
        sh(sys.executable, REPO / "machines/ic7300/tools/build_riic_eeprom_image.py",
           stdout=subprocess.DEVNULL)
    sh(sys.executable, REPO / "sdk/loader/build.py", stdout=subprocess.DEVNULL)
    flash = SCRATCH / "flash.bin"
    sh(sys.executable, REPO / "machines/ic7300/tools/build_flash.py",
       lt.PROFILE.output, flash, stdout=subprocess.DEVNULL)
    apps = [SCRATCH / "TXTONE.BIN", SCRATCH / "TXCRASH.BIN"]
    sh(sys.executable, REPO / "sdk/tools/build_app.py", "--keep", HERE / "build/app", "-o", apps[0],
       HERE / "main.c", stdout=subprocess.DEVNULL)
    sh(sys.executable, REPO / "sdk/tools/build_app.py", "--keep", CRASH_SRC / "build", "-o", apps[1],
       CRASH_SRC / "main.c", stdout=subprocess.DEVNULL)
    card = SCRATCH / "sdcard.img"
    sh(sys.executable, REPO / "machines/ic7300/tools/build_sdcard.py", "-o", card, "--size-mb", "128",
       stdout=subprocess.DEVNULL)
    sh("mmd", "-i", f"{card}@@1M", "::homebrew")
    sh("mcopy", "-i", f"{card}@@1M", *apps, "::homebrew/")
    return flash, card


class TxAudio:
    """The modulator's audio (s16le mono 48 kHz), collected in the background with the wall
    time each chunk arrived, so a scenario can take the part it covers."""

    RATE = 48000

    def __init__(self, path: str):
        for _ in range(100):
            try:
                self.s = socket.socket(socket.AF_UNIX)
                self.s.connect(path)
                break
            except OSError:
                time.sleep(0.1)
        self.chunks: list[tuple[float, bytes]] = []
        self.lock = threading.Lock()
        threading.Thread(target=self._run, daemon=True).start()

    def _run(self) -> None:
        while True:
            try:
                d = self.s.recv(65536)
            except OSError:
                return
            if not d:
                return
            with self.lock:
                self.chunks.append((time.time(), d))

    def since(self, t0: float) -> np.ndarray:
        with self.lock:
            raw = b"".join(d for t, d in self.chunks if t >= t0)
        return np.frombuffer(raw[:len(raw) // 2 * 2], dtype="<i2").astype(float) / 32768


def peaks(x: np.ndarray, n: int) -> list[float]:
    """The n strongest tones in x, in Hz (bins at least 100 Hz apart)."""
    spec = np.abs(np.fft.rfft(x * np.hanning(len(x))))
    hz = np.fft.rfftfreq(len(x), 1 / TxAudio.RATE)
    found = []
    for i in np.argsort(spec)[::-1]:
        if all(abs(hz[i] - f) > 100 for f in found):
            found.append(float(hz[i]))
        if len(found) == n:
            break
    return sorted(found)


def main() -> None:
    ap = argparse.ArgumentParser()
    ap.add_argument("--shots", type=Path, default=SCRATCH / "shots")
    ap.add_argument("--boot-wait", type=float, default=8.0, help="guest seconds after CI-V answers")
    ap.add_argument("--icount", help="-icount SPEC, or 'off'; default: SDK exact timing "
                    "(HB_ICOUNT overrides). Every wait here is in guest time.")
    ap.add_argument("--log", type=Path, help="QEMU stderr to this file")
    args = ap.parse_args()
    args.shots.mkdir(parents=True, exist_ok=True)
    sys.stdout.reconfigure(line_buffering=True)     # progress over the build host's pipe

    flash, card = build()
    loader = lt.nm(REPO / "sdk/loader/build/loader.elf")
    app = lt.nm(HERE / "build/app/app.elf")
    crash = lt.nm(CRASH_SRC / "build/app.elf")
    api = loader["g_api"]
    civ_port = free_tcp_port()
    txa_sock = str(Path(lt.QMP).with_name("txa.sock"))

    proc = subprocess.Popen([
        str(lt.QEMU), "-M", "icom-ic7300", "-display", "none", "-monitor", "none",
        "-kernel", str(flash),
        "-M", f"eeprom-image={REPO / 'machines' / 'ic7300' / 'riic2_eeprom.img'}",
        "-serial", f"tcp:127.0.0.1:{civ_port},server=on,wait=off",
        "-qmp", f"unix:{lt.QMP},server,nowait",
        "-chardev", f"socket,id=fpctl,path={lt.FPS},server=on,wait=off",
        "-chardev", f"socket,id=txa,path={txa_sock},server=on,wait=off",
        "-global", "ic7300-dsp.txaudio=txa",
        "-drive", f"if=sd,format=raw,file={card}",
    ] + lt.icount_args(args.icount), env=dict(os.environ, RZA1H_AF_TONE="none"), stdin=subprocess.DEVNULL,
        stderr=open(args.log, "w") if args.log else subprocess.DEVNULL)
    try:
        # Fresh EEPROMs can start in standby; power on before waiting for CI-V.
        emu = lt.Emu.connect(args.shots, proc)
        emu.boot(args.boot_wait)
        civ = Civ(civ_port)
        t0, up = time.time(), False
        while not up and time.time() - t0 < 600 and proc.poll() is None:
            try:
                up = len(civ.ask(b"\x03", 2)) >= 6
            except RuntimeError:
                pass
        check(up, f"radio up (CI-V answers after {time.time() - t0:.0f} s)")
        gsleep = emu.gsleep
        gnow = emu.gnow
        gsleep(args.boot_wait)
        txa = TxAudio(txa_sock)
        i32 = lambda a: struct.unpack("<i", emu.read(a, 4))[0]
        u8 = lambda a: emu.read(a, 1)[0]

        def pa() -> dict:
            s = lt.qmp_open(lt.QMP)
            r = lt.qmp_cmd(s, "qom-get", path="/machine/dsp", property="tx-meters")["return"]
            s.close()
            return dict(w.split("=", 1) for w in r.split() if "=" in w)

        def pocv() -> int:
            s = lt.qmp_open(lt.QMP)
            r = lt.qmp_cmd(s, "qom-get", path="/machine/sr595", property="dac")["return"]
            s.close()
            return int(dict(w.split("=", 1) for w in r.split() if "=" in w)["POCV"])

        def keyed() -> bool:
            return pa().get("tx") == "1"

        def status() -> dict:
            st, armed, reason, refusal, sent, on_ms, under, queued, pw, op = struct.unpack(
                "<4B4I2B2x", emu.read(app["g_status"], 24))
            return dict(state=st, armed=armed, reason=reason, refusal=refusal, sent=sent,
                        on_ms=on_ms, underruns=under, power=pw, operator=op)

        def wait_dialog(item: int, seconds: float = 30.0) -> bool:
            up = emu.wait_for(lambda: u8(lt.DIALOG_STATE) == item, seconds)
            if up:
                emu.expect(lambda: lt.panel_idle(emu), "popup drawing complete", 20)
            return up and u8(lt.DIALOG_STATE) == item

        def open_picker() -> None:
            """MENU > SET > SD Card > Homebrew Apps from the main screen. It used to retry
            the whole walk when a tap was lost to a busy host; lt.open_picker() waits for
            each screen before the next tap instead, and pages SET by its page state, so a
            second visit (SET reopens on its remembered page) needs no retry either."""
            lt.open_picker(emu)

        def set_freq(hz: int) -> None:
            check(civ.ask(b"\x05" + bytes.fromhex(f"{hz:010d}")[::-1]) == b"\xfb",
                  f"CI-V: tuned {hz / 1e6:.4f} MHz")

        def watch(seconds: float, until_runs: int | None = None) -> tuple[list, float]:
            """Poll the PA every ~50 ms; return [(t, tx, po)] and when the app's run ended."""
            log, t0, end = [], gnow(), None
            while gnow() - t0 < seconds:
                m = pa()
                on = m.get("tx") == "1"
                log.append((time.time(), on, float(m.get("po", "0W").rstrip("W")),
                            pocv() if on else None))
                if until_runs is not None and end is None and i32(app["g_runs"]) >= until_runs:
                    end = time.time()
                    if not log[-1][1]:
                        break
                time.sleep(0.02)
            return log, end

        def run(button: str, seconds: float = 12.0) -> tuple[list, dict, float]:
            runs = i32(app["g_runs"])
            t_tap = time.time()
            emu.touch(*BUTTON[button], 0.0)
            log, _ = watch(seconds, runs + 1)
            check(i32(app["g_runs"]) == runs + 1, f"{button}: the app's run finished")
            return log, status(), t_tap

        def on_span(log: list) -> tuple[float, float, float]:
            """First and last keyed poll, and the highest Po seen."""
            on = [(t, po, dac) for t, k, po, dac in log if k]
            if not on:
                return 0.0, 0.0, 0.0
            return on[0][0], on[-1][0], max(po for _, po, _ in on)

        def on_pocv(log: list) -> set:
            return {dac for _, k, _, dac in log if k}

        print("-- setup: 14.0745 MHz USB, RF POWER 100 %")
        set_freq(14_074_500)
        check(civ.ask(b"\x06\x01") == b"\xfb", "CI-V: USB")
        check(civ.ask(b"\x14\x0a\x02\x55") == b"\xfb", "CI-V: RF POWER 255")

        open_picker()
        check(lt.picker_labels(emu) == [b"TXCRASH", b"TXTONE"], "picker lists TXCRASH, TXTONE")

        print("-- load: nothing transmits")
        emu.touch(150, lt.ROW_Y[1], 0.0)
        log, _ = watch(4.0)
        check(not any(k for _, k, _, _ in log), f"no key-up while the app loads and idles ({len(log)} polls)")
        emu.shot("0-loaded")
        check(emu.word(api + 8) != 0 and emu.word(api + 12) == 1, "TXTONE running, input grabbed")

        print("-- arming")
        log, st, _ = run("1 TONE", 4.0)
        check(i32(app["g_last_rc"]) == NOT_ARMED, "1 TONE before ARM: refused, not armed")
        check(not any(k for _, k, _, _ in log), "  ...and the radio never keyed")

        t0 = gnow()
        emu.touch(*BUTTON["ARM"], 0.0)
        # The first arming writes the keyer's carrier file (352 KB) before asking.
        up = wait_dialog(ARM_ITEM)
        print(f"     popup up {gnow() - t0:.1f} guest s after the tap (carrier file written first)")
        emu.shot("1-arm-popup")
        check(up, "ARM: the radio's own YES/NO popup is up")
        check(emu.word(lt.GR3 + 0x20) & 3 == 1 and emu.word(api + 12) == 0,
              "  ...the app's canvas hidden and its input grab released by the loader")
        line0 = emu.cstr(emu.word(lt.PROFILE.addr("fw_message_records") + lt.PROFILE.value("FW_DIALOG_RECORD_ARM") * 0x4c + 4))
        check(line0 == b"TXTONE wants to transmit", f"  ...naming the app: {line0!r}")
        emu.touch(*NO, 0)
        emu.expect(lambda: i32(app["g_last_rc"]) == DECLINED and not status()["armed"],
                   "NO: declined, not armed", 30)
        check(emu.word(lt.GR3 + 0x20) & 3 == 2, "  ...canvas back")
        check(emu.cstr(emu.word(lt.PROFILE.addr("fw_message_records") + lt.PROFILE.value("FW_DIALOG_RECORD_ARM") * 0x4c + 4)) == b"Load the preset memory?",
              "  ...stock popup text restored")
        emu.touch(*BUTTON["ARM"], 0.0)
        check(wait_dialog(ARM_ITEM), "ARM again: popup up")
        emu.touch(*YES, 0)
        emu.expect(lambda: i32(app["g_last_rc"]) == OK and status()["armed"], "YES: armed", 30)
        emu.expect(lambda: emu.word(api + 12) == 1, "  ...input grab back once the finger lifted")
        emu.shot("2-armed")
        carrier = emu.cstr(SLOT8_PATH)
        check(carrier == b"C:\\IC-7300\\VoiceTx\\voicetx8.wav", "  ...voice memory T8 untouched")

        print("-- 1 TONE: 3 s of 1500 Hz at the app's 10 % ceiling")
        log, st, t_tap = run("1 TONE")
        first, last, po = on_span(log)
        x = txa.since(first)[: int(2.0 * TxAudio.RATE)]
        f = peaks(x, 1)
        print(f"     Po max {po:.1f} W, sent {st['sent']} samples ({st['on_ms']} ms on air), "
              f"{st['underruns']} late, tone {f[0]:.0f} Hz, rms {np.sqrt(np.mean(x ** 2)):.3f}")
        check(first > 0, "1 TONE: the radio keyed")
        check(st["reason"] == END_APP and abs(st["sent"] - 24000) <= 600,
              f"  ...ended by the app after its 3 s ({st['sent']} samples)")
        # 1 %: exact under the default -icount; in real time (--icount off) the emulator's DMA
        # falls behind now and then and repeats a buffer, which stretches the audio a few %.
        check(abs(f[0] - 1500) < 15, f"  ...the modulator carries 1500 Hz ({f[0]:.0f})")
        check(st["power"] == 10 and st["operator"] == 100, "  ...power 10 % of RF POWER 100 %")
        dacs = on_pocv(log)
        print(f"     POCV on air {sorted(dacs)} (255 at 100 %, 51 at 5 %)")
        check(dacs and max(dacs) < 100, f"  ...the PA's set point capped: POCV {sorted(dacs)}, not 255")
        check(po < 11, f"  ...Po {po:.1f} W, no more than 10 W of 100")
        check(u8(RF_POWER_NOW) == 255, "  ...RF POWER back to 255 afterwards")
        check(emu.cstr(SLOT8_PATH) == carrier, "  ...T8's file name back")

        print("-- 2 TONE: 700 + 1900 Hz")
        log, st, _ = run("2 TONE")
        first, last, po = on_span(log)
        f = peaks(txa.since(first)[: int(2.0 * TxAudio.RATE)], 2)
        print(f"     tones {f[0]:.0f} + {f[1]:.0f} Hz, Po max {po:.1f} W")
        check(first > 0 and abs(f[0] - 700) < 7 and abs(f[1] - 1900) < 19,
              f"2 TONE: keyed, the modulator carries 700 and 1900 Hz ({f[0]:.0f}, {f[1]:.0f})")
        emu.shot("3-after-tones")

        print("-- duration limit")
        log, st, _ = run("LONG")
        first, last, _ = on_span(log)
        print(f"     on air {st['on_ms']} ms, sent {st['sent']}")
        # Two limits, whichever comes first: 4 s of audio on air (the sample count), or 4 s + 1 s
        # of the firmware's clock (a backstop for a keyer that falls behind -- on a loaded host
        # the emulator's UI loop, which pumps the audio, can run slow).
        by_samples = abs(st["sent"] - 32000) <= 600
        by_clock = 5000 <= st["on_ms"] <= 5300
        check(st["reason"] == END_DURATION and (by_samples or by_clock),
              f"LONG: ended by the 4 s limit ({st['sent'] / 8000:.2f} s of audio, "
              f"{st['on_ms']} ms on air: {'the sample count' if by_samples else 'the clock backstop'})")
        check(not keyed(), "  ...unkeyed")

        print("-- watchdog")
        log, st, _ = run("STALL")
        print(f"     sent {st['sent']} samples, {st['underruns']} of them substituted silence")
        check(st["reason"] == END_WATCHDOG, "STALL: ended by the watchdog")
        check(abs(st["sent"] - 8000 - 4000) <= 800,
              f"  ...about 0.5 s after the audio ran out ({(st['sent'] - 8000) / 8:.0f} ms)")

        def abort_with(what: str, act) -> tuple[dict, float]:
            """Start 1 TONE, let it run a guest second, then act; return the status and the
            guest time from the act to the radio unkeying."""
            runs = i32(app["g_runs"])
            emu.touch(*BUTTON["1 TONE"], 0.0)
            t0 = gnow()
            while not keyed() and gnow() - t0 < 5:
                time.sleep(0.02)
            check(keyed(), f"{what}: 1 TONE keyed")
            gsleep(1.0)
            t_act = gnow()
            act()
            while keyed() and gnow() - t_act < 3:
                time.sleep(0.02)
            dt = gnow() - t_act
            watch(3.0, runs + 1)
            return status(), dt

        print("-- abort: a front-panel key")
        st, dt = abort_with("NB", lambda: emu.fp.press("NB"))
        print(f"     unkeyed {dt * 1000:.0f} guest ms after NB went down, {st['sent'] / 8:.0f} ms sent")
        check(st["reason"] == END_KEY and dt < 0.5, "NB ends the transmission at once")

        print("-- abort: a touch")
        st, dt = abort_with("touch", lambda: emu.fp.touch(240, 236, 0.1))   # no button there
        print(f"     unkeyed {dt * 1000:.0f} guest ms after the touch")
        check(st["reason"] == END_TOUCH and dt < 0.5, "a touch ends it at once")

        print("-- power: RF POWER 5 %, below the app's 10 %")
        check(civ.ask(b"\x14\x0a\x00\x13") == b"\xfb", "CI-V: RF POWER 13 (5 %)")
        log, st, _ = run("1 TONE")
        _, _, po = on_span(log)
        dacs = on_pocv(log)
        print(f"     Po max {po:.1f} W, POCV {sorted(dacs)}, power {st['power']} % of {st['operator']} %")
        check(st["power"] == 5 and dacs == {51} and po < 5.5,
              f"the operator's 5 % holds, not the app's 10 % (POCV {sorted(dacs)}, {po:.1f} W)")
        check(u8(RF_POWER_NOW) == 13, "  ...and RF POWER is still 13 afterwards")
        civ.ask(b"\x14\x0a\x02\x55")

        print("-- band edge: 14.400 MHz is outside 20 m")
        set_freq(14_400_000)
        log, st, _ = run("1 TONE", 5.0)
        check(i32(app["g_last_rc"]) == REFUSED and st["reason"] == END_REFUSED and st["refusal"] == lt.PROFILE.value("FW_VOICE_TX_REFUSAL"),
              f"refused by the firmware (its code {st['refusal']})")
        check(not any(k for _, k, _, _ in log), "  ...and never keyed")
        emu.shot("4-refused")
        set_freq(14_074_500)

        print("-- mode: USB-D")
        check(civ.ask(b"\x1a\x06\x01\x01") == b"\xfb", "CI-V: USB-D")
        log, st, _ = run("1 TONE", 4.0)
        check(i32(app["g_last_rc"]) == MODE and not any(k for _, k, _, _ in log),
              "refused (not in USB), never keyed")
        civ.ask(b"\x06\x01")

        print("-- exit")
        emu.touch(*BUTTON["X"], 2.5)
        check(u8(app["g_app_done"]) == 1 and emu.word(api + 8) == 0, "X: app gone")
        check(not keyed(), "  ...not keyed")

        print("-- crash: TXCRASH faults on air")
        open_picker()                       # the CI-V mode changes went back to the main screen
        emu.shot("5-picker-again")
        emu.touch(150, lt.ROW_Y[0], 0.5)
        up = wait_dialog(ARM_ITEM)
        emu.shot("6-txcrash-arm")
        check(up, "TXCRASH: arm popup (consent didn't carry over)")
        emu.touch(*YES, 0.0)
        t0 = gnow()
        while i32(crash["g_stage"]) < 2 and gnow() - t0 < 10:
            time.sleep(0.02)
        check(keyed(), "  ...on air")
        while i32(crash["g_stage"]) < 3 and gnow() - t0 < 15:
            time.sleep(0.02)
        t_crash = gnow()
        while keyed() and gnow() - t_crash < 5:
            time.sleep(0.02)
        dt = gnow() - t_crash
        gsleep(1.5)
        emu.shot("7-crashed")
        kind, pc, addr = (emu.word(loader["g_fault"] + o) for o in (4, 8, 12))
        print(f"     unkeyed {dt * 1000:.0f} ms after the fault; fault kind {kind}, pc {pc:#x}, "
              f"address {addr:#x}")
        check(emu.word(loader["g_fault"]) == 1 and kind == 1 and addr == 0x30000000,
              "the loader caught the data abort at 0x30000000")
        check(not keyed() and dt < 1.0, "  ...and the radio unkeyed")
        check(emu.word(api + 8) == 0 and emu.word(api + 12) == 0, "  ...app torn down")
        check(u8(lt.DIALOG_STATE) == OK_ITEM, "  ...the loader says so in a popup")
        f0 = civ.freq()
        check(f0 == 14_074_500, "  ...the radio still answers CI-V")
        emu.touch(*lt.OK_BUTTON, 2.0)
        check(emu.word(lt.OK_RECORD + 4) == lt.OK_RECORD_STOCK_LINE0, "  ...stock popup text restored")
        open_picker()
        emu.touch(150, lt.ROW_Y[1], 3.0)
        check(emu.word(api + 8) != 0, "  ...and another app starts")
        emu.shot("8-relaunch")
        emu.touch(*BUTTON["X"], 2.5)
        print("ALL PASS")
    finally:
        proc.terminate()
        proc.wait()


if __name__ == "__main__":
    main()
