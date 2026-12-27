#!/usr/bin/env python3
"""Exercise ten fresh SQ6EMM v14 FT8 QSO transmissions and check raw SSIF0 phase.

No network, host audio or real radio is used. Inputs and outputs stay private.
Use emu/.venv/bin/python3 (numpy, scipy, Pillow) and a built qemu-system-arm.
See notes/apps.md for firmware/app preparation and the measured result.
"""
from __future__ import annotations

import argparse
import datetime as dt
import hashlib
import json
import shlex
import shutil
import subprocess
import tempfile
import wave
from pathlib import Path

import numpy as np
from scipy.signal import resample_poly

import app_run
import build_sdcard
import probe_boot
from ft8_tx_dma import compare as compare_dma
from ft8_tx_phase import measure_phase
from standby_check import Qmp

FS = 48000
SYMBOL = 7680                         # 160 ms, 6.25 baud
COSTAS = [3, 1, 4, 0, 6, 5, 2]
GRAY = [0, 1, 3, 2, 5, 6, 4, 7]
RTC = "2026-11-22T12:00:00"
MYCALL, GRID = "ZZ0EMU", "IO86"
CQ = "CQ GM4BRI IO86"
EXPECTED = f"GM4BRI {MYCALL} {GRID}"
FT8_ICOUNT = probe_boot.ICOUNT_HEADLESS


class PhaseContinuityError(ValueError):
    """Keep the complete measurement available even when the strict case fails."""
    def __init__(self, result: dict):
        self.result = result
        phase = result["phase"]
        super().__init__(f"phase continuity: maximum {phase['max_step_rad']:.6f} rad "
                         f"at frame {phase['frame']}, limit {phase['limit_rad']} rad; "
                         f"{phase['low_amplitude_splices']} low-amplitude splices")


def generator(app: Path) -> list[int]:
    """Read the public FT8 LDPC(174,91) table from the private v14 app.

    This container has neither ft8sim nor an FT8 library. Keep the app's bytes
    outside git; use only its protocol table, with our own packing/CRC/modulator.
    The waveform and tone comparison do not call the app's encoder.
    """
    b = app.read_bytes()
    if (len(b) != 63512 or b[:4] != b"ICAP" or
            b[0xf004:0xf00c] != bytes(GRAY)):
        raise ValueError("expected the 705E 20261119v14 FT8.APP protocol table")
    return [int.from_bytes(b[i:i + 12], "big") >> 5
            for i in range(0xec10, 0xec10 + 83 * 12, 12)]


def pack_call(call: str) -> int:
    if call == "CQ":
        return 2
    if len(call) < 3:
        raise ValueError(f"not a standard callsign: {call}")
    call = (call if call[2].isdigit() else " " + call).ljust(6)
    if len(call) != 6:
        raise ValueError(f"not a standard callsign: {call}")
    n = " 0123456789ABCDEFGHIJKLMNOPQRSTUVWXYZ".index(call[0])
    n = 36 * n + "0123456789ABCDEFGHIJKLMNOPQRSTUVWXYZ".index(call[1])
    n = 10 * n + int(call[2])
    for c in call[3:]:
        n = 27 * n + " ABCDEFGHIJKLMNOPQRSTUVWXYZ".index(c)
    return n + 2063592 + 4194304


def payload(message: str) -> str:
    a, b, grid = message.split()
    if (len(grid) != 4 or not all("A" <= c <= "R" for c in grid[:2]) or
            not grid[2:].isdigit()):
        raise ValueError(f"not a four-character locator: {grid}")
    g = ((ord(grid[0]) - 65) * 18 + ord(grid[1]) - 65) * 100 + int(grid[2:])
    # Type 1: two (28-bit call, /R flag) pairs, R flag, 15-bit grid, 3-bit type.
    return f"{pack_call(a):028b}0{pack_call(b):028b}00{g:015b}001"


def crc14(bits: str) -> int:
    r = 0
    for bit in bits + "00000":          # 77 message bits + 5 zero padding bits
        feedback = (r >> 13) ^ int(bit)
        r = (r << 1) & 0x3fff
        if feedback:
            r ^= 0x2757
    return r


def encode(message: str, matrix: list[int]) -> list[int]:
    data = payload(message)
    data += f"{crc14(data):014b}"
    systematic = int(data, 2)
    data += "".join(str((systematic & row).bit_count() % 2) for row in matrix)
    symbols = [GRAY[int(data[i:i + 3], 2)] for i in range(0, 174, 3)]
    return COSTAS + symbols[:29] + COSTAS + symbols[29:] + COSTAS


def write_wav(path: Path, x: np.ndarray, fs: int = FS) -> None:
    with wave.open(str(path), "wb") as w:
        w.setparams((1, 2, fs, 0, "NONE", "not compressed"))
        w.writeframes(np.clip(np.rint(x), -32768, 32767).astype("<i2").tobytes())


def make_cq(path: Path, matrix: list[int]) -> None:
    """A clean, continuous-phase 15 s fixture; optional --wav accepts the old mix."""
    f = np.repeat(600 + 6.25 * np.array(encode(CQ, matrix)), SYMBOL)
    x = np.sin(np.cumsum(2 * np.pi * f / FS)) * 8192
    x = np.pad(x, (FS // 2, 15 * FS - FS // 2 - len(x)))
    write_wav(path, x)


def analyse(wav: Path, matrix: list[int], start_ns: int,
            expected: str = EXPECTED) -> dict:
    with wave.open(str(wav)) as w:
        if (w.getframerate(), w.getsampwidth(), w.getnchannels()) != (FS, 2, 2):
            raise ValueError("capture must be 48 kHz stereo PCM16")
        stereo = np.frombuffer(w.readframes(w.getnframes()), "<i2").reshape(-1, 2)
    channel = int(np.argmax(np.sum(stereo.astype(float) ** 2, axis=0)))
    x = stereo[:, channel].astype(float)
    peak = np.max(np.abs(x), initial=0)
    if peak < 100:
        raise ValueError(f"no transmit audio (peak {peak})")
    active = np.flatnonzero(np.abs(x) > peak * 0.01)
    first, last = int(active[0]), int(active[-1])
    duration = (last - first + 1) / FS
    if abs(duration - 12.64) > 0.04:
        raise ValueError(f"TX duration {duration:.6f} s, expected 12.64 s")
    # The amplitude ramp can hide the first few ms. Fit symbol centres, clear of
    # the GFSK transitions, and allow that small offset in the duration check.
    frequencies = []
    n = FS * 8 // 100
    for i in range(79):
        pos = first + i * SYMBOL + (SYMBOL - n) // 2
        segment = x[pos:pos + n]
        if len(segment) != n or np.sqrt(np.mean(segment ** 2)) < peak * 0.05:
            raise ValueError(f"missing audio at symbol {i}")
        # A phase step can move the FFT's largest bin away from the tone. Fit
        # zero crossings in the longest uninterrupted run instead, without using
        # the expected tones to choose or correct the measured frequency.
        k = np.flatnonzero((segment[:-1] < 0) & (segment[1:] >= 0))
        crossings = k - segment[k] / (segment[k + 1] - segment[k])
        if len(crossings) < 13:
            raise ValueError(f"too few cycles at symbol {i}")
        hz = FS / np.diff(crossings)
        clean = np.abs(hz - np.median(hz)) < 1.0
        bad = np.flatnonzero(~clean)
        if len(bad) > len(hz) * 0.15:
            raise ValueError(f"unstable tone at symbol {i}")
        bounds = [-1, *bad.tolist(), len(hz)]
        a, b = max(zip(bounds[:-1], bounds[1:]), key=lambda ab: ab[1] - ab[0])
        run = crossings[a + 1:b + 1]
        if len(run) < 13:
            raise ValueError(f"no stable 12-cycle run at symbol {i}")
        slope = np.polyfit(np.arange(len(run)), run, 1)[0]
        frequencies.append(FS / slope)
    f = np.array(frequencies)
    base = float(np.min(f))
    tones = np.rint((f - base) / 6.25).astype(int)
    if np.any((tones < 0) | (tones > 7)):
        raise ValueError("frequencies do not fit eight FT8 tones")
    base = float(np.median(f - tones * 6.25))
    spacing = float(np.polyfit(tones, f, 1)[0])
    residual = float(np.max(np.abs(f - base - tones * 6.25)))
    if residual > 0.4:
        raise ValueError(f"tone grid residual {residual:.3f} Hz exceeds 0.4 Hz")
    want = encode(expected, matrix)
    mismatches = np.flatnonzero(tones != want).tolist()
    if mismatches:
        raise ValueError(f"tone sequence differs from {expected!r} at {mismatches}")
    # Also verify recovered message bits and CRC explicitly, without an FEC decoder.
    codeword = "".join(f"{GRAY.index(t):03b}" for t in [*tones[7:36], *tones[43:72]])
    if codeword[:77] != payload(expected) or int(codeword[77:91], 2) != crc14(codeword[:77]):
        raise ValueError("recovered payload/CRC mismatch")
    onset = start_ns / 1e9 + first / FS
    result = dict(message=expected, channel="LR"[channel], frames=len(x),
                  capture_start_ns=start_ns, onset_guest_s=onset,
                  slot_phase_s=onset % 15, duration_s=duration,
                  tone0_hz=base, spacing_hz=spacing, max_tone_error_hz=residual,
                  phase=measure_phase(x, first, last, f),
                  symbols="".join(map(str, tones)), symbols_matching=79,
                  crc14=f"{crc14(codeword[:77]):04x}")
    # Required even when the tone/payload/CRC/LDPC case passes. The frequency
    # fitter may discard bad cycles; the phase case examines every splice.
    if not result["phase"]["passed"]:
        raise PhaseContinuityError(result)
    # WSJT-X is optional. Decode a period-aligned 12 kHz copy when available.
    if shutil.which("jt9"):
        offset = int(round((onset % 15 - 0.5) * FS))
        slot = np.zeros(15 * FS)
        burst = x[first:last + 1]
        pos = max(0, FS // 2 + offset)
        slot[pos:pos + len(burst)] = burst[:len(slot) - pos]
        decode_wav = wav.with_name("tx-12k.wav")
        write_wav(decode_wav, resample_poly(slot, 1, 4), 12000)
        r = subprocess.run(["jt9", "-8", str(decode_wav)], cwd=wav.parent,
                           capture_output=True, text=True, timeout=120)
        (wav.parent / "jt9.txt").write_text(r.stdout + r.stderr)
        if r.returncode or expected not in r.stdout:
            raise ValueError("jt9 did not decode the expected reply; see jt9.txt")
        result["decoder"] = r.stdout.strip()
    return result


class Radio(app_run.Radio):
    """Reuse app_run's guest-timed touch/key helpers with socket-free QMP."""
    def __init__(self, firmware: Path, card: Path, out: Path, timeout: int,
                 icount: str = FT8_ICOUNT):
        self.tmp = out
        self.base = dt.datetime.fromisoformat(RTC).replace(tzinfo=dt.timezone.utc)
        self.keys = {0x33: 0, 0x34: 0}
        qemu = next(p for p in probe_boot.QEMU_CANDIDATES if p.exists())
        flash = firmware / "flash.bin"
        cmd = [str(qemu), "-M", "icom-ic705", "-display", "none", "-kernel", str(flash),
               "-serial", "none", "-monitor", "none", "-qmp", "stdio", "-net", "none",
               "-drive", f"if=sd,format=raw,file={card}",
               *probe_boot.board_args(icount=icount, flash=flash,
                                      fpga_flash=firmware / "fpga-flash.bin"),
               "-rtc", f"base={RTC},clock=vm"]
        (out / "command.txt").write_text(shlex.join(cmd) + "\n")
        self.log = (out / "qemu.log").open("w")
        self.proc = subprocess.Popen(cmd, stdin=subprocess.PIPE, stdout=subprocess.PIPE,
                                     stderr=self.log)
        self.qmp = Qmp(self.proc, timeout)

    def cmd(self, execute, **arguments):
        return {"return": self.qmp.cmd(execute, **arguments)}

    def close(self):
        try:
            if self.proc.poll() is None:
                self.cmd("quit")
                self.proc.wait(timeout=10)
        finally:
            if self.proc.poll() is None:
                self.proc.kill()
                self.proc.wait()
            self.log.close()


def analyse_capture(wav: Path, matrix: list[int], start_ns: int,
                    require_dma: bool = False) -> dict:
    failure = None
    try:
        result = analyse(wav, matrix, start_ns)
    except PhaseContinuityError as e:
        result, failure = e.result, e
    if require_dma or Path(str(wav) + ".dma.jsonl").exists():
        evidence = compare_dma(wav, result["phase"]["events"], int(result["channel"] == "R"))
        (wav.parent / "dma-result.json").write_text(json.dumps(evidence, indent=2) + "\n")
        result["dma"] = evidence
        if (evidence["mismatch_frames"] or evidence["alternation_errors"] or
                evidence["slot_resets"]):
            raise ValueError("DMA RAM/WAV transport differs; see dma-result.json")
    if failure:
        raise failure
    return result


def configure_identity(r: Radio, out: Path) -> None:
    def click(x, y, hold=400):
        r.tap(x, y, hold)
        r.wait(500)

    r.key("MENU")
    click(428, 206)                     # SET, page 1
    click(180, 180)                     # My Station
    click(180, 55)                      # My Call Sign
    click(180, 55, 1300)                # MY1: quick menu
    click(150, 55)                      # Edit
    r.wait(1000)
    click(90, 194)                      # Z
    click(90, 194)                      # Z
    click(45, 244)                      # alphabet -> digits
    click(385, 92)                      # 0
    click(45, 244)                      # digits -> alphabet
    click(104, 92)                      # E
    click(328, 194)                     # M
    click(264, 92)                      # U
    click(445, 194)                     # ENT
    click(150, 55)                      # select MY1
    r.shot(out / "mycall.png")
    r.key("MENU")                      # main screen
    r.key("MENU")
    click(275, 243)                     # MENU page 2
    click(145, 185)                     # GPS
    click(175, 55)                      # GPS Set
    click(175, 55)                      # GPS Select
    click(175, 180)                     # Manual
    click(175, 180)                     # Manual Position
    click(175, 55, 1300)                # quick menu
    click(145, 55)                      # Edit
    click(175, 55)                      # latitude keypad
    r.wait(1500)
    click(204, 141)                     # 5
    click(339, 141)                     # 6: 56 degrees N, minutes default 00.00
    click(445, 194)
    r.wait(1500)
    click(175, 118)                     # longitude keypad
    r.wait(1500)
    click(339, 92)                      # 3 degrees
    click(450, 44)                      # select minutes (fields do not auto-advance)
    click(69, 92)                       # 1
    click(204, 92)                      # 2: 12.00 minutes
    click(204, 244)                     # hundredths: 0
    click(204, 244)                     # hundredths: 0
    click(445, 92)                      # E -> W
    click(445, 194)
    r.wait(1500)
    click(80, 240)                      # Write
    r.wait(1500)
    click(232, 192)                     # Yes
    r.shot(out / "manual-position.png")


def configure_modulation(r: Radio, out: Path) -> None:
    def click(x, y):
        r.tap(x, y)
        r.wait(500)

    r.key("MENU")                      # return from GPS to main
    r.key("MENU")
    click(205, 243)                     # MENU page 1
    click(428, 206)                     # SET
    click(450, 160)                     # SET page 2
    click(180, 180)                     # Connectors
    click(450, 160)                     # Connectors page 2
    click(180, 55)                      # MOD Input
    click(180, 240)                     # DATA MOD
    click(180, 240)                     # WLAN
    r.shot(out / "data-mod-wlan.png")
    r.key("MENU")


def transmit(r: Radio, out: Path, wav: Path, matrix: list[int]) -> dict:
    r.until(20000)
    r.set("/machine/audio", "af", "off")
    configure_identity(r, out)
    print("Configured MYCALL and manual position", flush=True)
    configure_modulation(r, out)
    print("Configured DATA MOD = WLAN", flush=True)
    for _ in range(3):                  # RTTY -> RTTY-R -> FT8 (already USB-D internally)
        r.tap(43, 39)
        r.wait(1000)
        r.tap(238, 192)
        r.wait(1000)
    r.wait(4000)
    r.shot(out / "ft8-mode.png")
    r.af_on_period(f"file:{wav}", 15, 0)
    rx_slot = round(r.vms() / 15000)
    r.wait(14000)                       # one complete 12.64 s signal; avoid a second CQ
    r.set("/machine/audio", "af", "off")
    r.wait(20000)                       # let the low-priority decoder finish
    r.shot(out / "cq.png")
    print("Selecting the decoded CQ", flush=True)
    capture = out / "tx.wav"
    # The trace embeds MTU4's debug-ch4; its TGRA_4 and refused-clear history
    # is recorded only while the shared MTU2 model's opt-in debug flag is on.
    r.set("/machine/soc/mtu2", "debug", True)
    r.set("/machine/audio", "tx-dma-trace", True)
    r.set("/machine/audio", "tx-wav", str(capture))
    r.tap(150, 176)
    start_ns = r.cmd("qom-get", path="/machine/audio", property="tx-wav-start-ns")["return"]
    (out / "capture.json").write_text(json.dumps(dict(start_ns=start_ns, rx_slot=rx_slot)) + "\n")
    r.wait(1500)
    r.shot(out / "proposal.png")
    r.tap(160, 193)                     # owner confirms TX?, at least 1 s after proposal
    r.wait(1000)
    r.shot(out / "armed.png")
    print("Observing app PTT and capturing SSIF0", flush=True)
    trace = []
    end = r.vms() + 46000
    seen_tx = False
    with (out / "ptt.jsonl").open("w", buffering=1) as evidence:
        while r.vms() < end:
            line = r.qmp.hmp("xp /2bx 0x203809a0")
            values = [int(v, 16) for v in line.split(":", 1)[1].split()]
            trace.append(dict(vms=r.vms(), state=values[0], status=values[1]))
            evidence.write(json.dumps(trace[-1]) + "\n")
            if values == [3, 0xbe]:
                if not seen_tx:
                    r.shot(out / "ptt.png")
                seen_tx = True
            if seen_tx and values == [0, 0x40]:
                r.wait(1000)
                break
            r.wait(250)
    r.set("/machine/audio", "tx-wav", "")
    r.shot(out / "after-tx.png")
    (out / "ptt.json").write_text(json.dumps(trace, indent=2) + "\n")
    result = analyse_capture(capture, matrix, start_ns, require_dma=True)
    return verify_run(result, trace, rx_slot)


def verify_run(result: dict, trace: list[dict], rx_slot: int) -> dict:
    if abs(result["slot_phase_s"] - 0.5) > 0.1:
        raise ValueError(f"TX onset is not at the FT8 half-second: {result['slot_phase_s']}")
    tx_slot = int(result["onset_guest_s"] // 15)
    if tx_slot % 2 == rx_slot % 2:
        raise ValueError("TX used the CQ station's slot instead of the opposite slot")
    keyed = [s for s in trace if (s["state"], s["status"]) == (3, 0xbe)]
    if not keyed or trace[-1]["state"] != 0:
        raise ValueError("firmware did not enter TX state 3/BE and return to RX")
    onset_ms = result["onset_guest_s"] * 1000
    last_ms = onset_ms + result["duration_s"] * 1000
    for sample in trace:
        if (onset_ms + 300 < sample["vms"] < last_ms - 300 and
                (sample["state"], sample["status"]) != (3, 0xbe)):
            raise ValueError("transmit audio was observed outside firmware TX state 3/BE")
    result.update(rx_slot=rx_slot, tx_slot=tx_slot,
                  first_ptt_ms=keyed[0]["vms"], last_ptt_ms=keyed[-1]["vms"])
    return result


def main() -> int:
    ap = argparse.ArgumentParser(description=__doc__)
    # private/ic705/patched holds one build_flash.py directory per SQ6EMM build
    # (705E_20261119v14/...); an isolated sandbox had the v14 files flat in patched/.
    ap.add_argument("--firmware", type=Path,
                    default=probe_boot.PRIVATE / "patched" / "705E_20261119v14",
                    help="v14 build_flash.py --out-dir directory")
    ap.add_argument("--apps", type=Path, default=probe_boot.PRIVATE / "apps/705E-20261119v14")
    ap.add_argument("--wav", type=Path, help="optional receive recording; default a clean CQ fixture")
    ap.add_argument("--out", type=Path,
                    default=probe_boot.PRIVATE / "ft8-tx" / dt.datetime.now().strftime("%Y%m%d-%H%M%S"))
    ap.add_argument("--secs", type=int, default=2400, help="wall-clock cap for QMP")
    ap.add_argument("--icount", default=FT8_ICOUNT,
                    help="QEMU instruction clock (recorded in command.txt)")
    ap.add_argument("--captures", type=int, default=10,
                    help="consecutive fresh-boot captures (default 10; 1 for investigation)")
    ap.add_argument("--analyse", type=Path, help="only analyse a previously captured WAV")
    ap.add_argument("--verify", type=Path, help="recheck WAV, timing and PTT from a completed run")
    ap.add_argument("--start-ns", type=int, default=0, help="tx-wav-start-ns for --analyse")
    a = ap.parse_args()
    if a.captures < 1:
        ap.error("--captures must be positive")
    a.out = a.out.resolve()
    a.out.mkdir(parents=True, exist_ok=True)
    try:
        matrix = generator(a.apps / "FT8.APP")
        if a.verify:
            run = a.verify.resolve()
            meta = json.loads((run / "capture.json").read_text())
            trace = [json.loads(line) for line in (run / "ptt.jsonl").read_text().splitlines()]
            result = verify_run(analyse_capture(run / "tx.wav", matrix, meta["start_ns"]),
                                trace, meta["rx_slot"])
        elif a.analyse:
            result = analyse_capture(a.analyse.resolve(), matrix, a.start_ns)
        else:
            for name in ("flash.bin", "fpga-flash.bin"):
                if not (a.firmware / name).is_file():
                    raise ValueError(f"missing v14 {a.firmware / name}")
            runs = []
            for i in range(a.captures):
                out = a.out if a.captures == 1 else a.out / f"capture-{i + 1:02d}"
                out.mkdir(parents=True, exist_ok=True)
                wav = a.wav.resolve() if a.wav else out / "cq.wav"
                if not a.wav:
                    make_cq(wav, matrix)
                print(f"Capture {i + 1}/{a.captures}", flush=True)
                try:
                    # A fresh sparse 4 GiB SDHC card and VM each time. Persistent
                    # app state and earlier transmissions cannot repair a run.
                    with tempfile.TemporaryDirectory(prefix="card-", dir=out) as tmp:
                        card = Path(tmp) / "card.img"
                        build_sdcard.build(card, 4096, False, a.apps.resolve(), None, [])
                        r = Radio(a.firmware.resolve(), card, out, a.secs, a.icount)
                        try:
                            one = transmit(r, out, wav, matrix)
                        finally:
                            r.close()
                    one["passed"] = True
                except PhaseContinuityError as e:
                    one = dict(e.result, passed=False, error=str(e))
                (out / "result.json").write_text(json.dumps(one, indent=2) + "\n")
                phase = one["phase"]
                print(f"{'PASS' if one['passed'] else 'FAIL'}: capture {i + 1}, "
                      f"max phase step {phase['max_step_rad']:.6f} rad "
                      f"(limit {phase['limit_rad']} rad)", flush=True)
                runs.append(dict(capture=i + 1, passed=one["passed"],
                                 max_step_rad=phase["max_step_rad"],
                                 frame=phase["frame"], result=str(out / "result.json")))
            result = dict(captures=runs, passed=all(r["passed"] for r in runs),
                          consecutive_passes=next((i for i, r in enumerate(reversed(runs))
                                                   if not r["passed"]), len(runs)),
                          app_sha256=hashlib.sha256((a.apps / "FT8.APP").read_bytes()).hexdigest(),
                          flash_sha256=hashlib.sha256((a.firmware / "flash.bin").read_bytes()).hexdigest())
            # Keep a single capture's detailed report intact as well.
            report = "summary.json" if a.captures == 1 else "result.json"
            (a.out / report).write_text(json.dumps(result, indent=2) + "\n")
            print(json.dumps(result, indent=2))
            return 0 if result["passed"] else 1
        (a.out / "result.json").write_text(json.dumps(result, indent=2) + "\n")
        print(json.dumps(result, indent=2))
        print(f"PASS: {result['message']}; 79 tones, payload, CRC, LDPC and phase continuity")
        return 0
    except (ValueError, RuntimeError, TimeoutError, OSError, subprocess.SubprocessError) as e:
        if isinstance(e, PhaseContinuityError):
            (a.out / "result.json").write_text(json.dumps(e.result, indent=2) + "\n")
        print(f"FAIL: {e}; evidence: {a.out}")
        return 1


if __name__ == "__main__":
    raise SystemExit(main())
