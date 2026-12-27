#!/usr/bin/env python3
"""Firmware-free behavioural tests; fixtures are generated here, never captured."""
import random
import contextlib
import io
import json
import tempfile
import unittest
import wave
from pathlib import Path
from unittest.mock import patch

import numpy as np
from scipy.ndimage import gaussian_filter1d
from scipy.signal import resample_poly

from ft8_tx_check import EXPECTED, PhaseContinuityError, analyse, encode, main
from ft8_tx_phase import FS, SYMBOL, PHASE_LIMIT_RAD, FIT_SAMPLES, measure_phase


def waveform(frequencies, phase=0., smooth=False):
    f = np.repeat(frequencies, SYMBOL).astype(float)
    if smooth:
        f = gaussian_filter1d(f, FS * .012, mode="nearest")
    return np.rint(8192 * np.sin(phase + np.cumsum(2 * np.pi * f / FS)))


class PhaseTests(unittest.TestCase):
    def measure(self, x, f):
        return measure_phase(x, 0, len(x) - 1, np.asarray(f))

    def test_extreme_tone_transitions_and_arbitrary_start_phase(self):
        # Frequency may change at a boundary without a phase discontinuity.
        # Include both abrupt CPFSK and smooth FT8-like GFSK, in both directions.
        for smooth in (False, True):
            for phase in np.linspace(0, 2 * np.pi, 33):
                with self.subTest(smooth=smooth, phase=phase):
                    f = [600., 643.75, 600.]
                    result = self.measure(waveform(f, phase, smooth), f)
                    self.assertTrue(result["passed"], result["max_step_rad"])
                    self.assertLess(result["max_step_rad"], PHASE_LIMIT_RAD)

    def test_dropped_and_duplicated_samples_at_all_carrier_phases(self):
        f = [600., 643.75, 600.]
        # DMA edges, symbol edges, close to a symbol edge, and symbol centres.
        for pos in (36, 72, SYMBOL - 1, SYMBOL, SYMBOL + 1, SYMBOL + SYMBOL // 2):
            for phase in np.linspace(0, 2 * np.pi, 17):
                x = waveform(f, phase)
                for name, bad in (("drop", np.delete(x, pos)),
                                  ("duplicate", np.insert(x, pos, x[pos]))):
                    with self.subTest(pos=pos, phase=phase, cause=name):
                        result = self.measure(bad, f)
                        self.assertFalse(result["passed"])
                        self.assertGreater(result["max_step_rad"], PHASE_LIMIT_RAD)
                        self.assertTrue(any(e["first_frame"] <= pos + 2 and
                                            e["last_frame"] >= pos - 2
                                            for e in result["events"]))

    def test_phase_reset_inside_symbol_and_at_boundary(self):
        f = [600., 643.75, 600.]
        for pos in (SYMBOL, SYMBOL + SYMBOL // 2):
            phase = np.cumsum(2 * np.pi * np.repeat(f, SYMBOL) / FS)
            phase[pos:] += .25
            result = self.measure(np.rint(8192 * np.sin(phase)), f)
            self.assertFalse(result["passed"])
            # At the splice, neither short fit includes the other side's samples.
            event = next(e for e in result["events"]
                         if e["first_frame"] <= pos <= e["last_frame"])
            self.assertGreater(event["max_step_rad"], .20)
            region = result["boundaries"][0] if pos == SYMBOL else result["interiors"][1]
            self.assertGreater(region["max_step_rad"], PHASE_LIMIT_RAD)

    def test_silent_buffer_cannot_pass_zero_phase(self):
        f = [600., 600., 600.]
        x = waveform(f)
        x[SYMBOL + 36:SYMBOL + 72] = 0
        result = self.measure(x, f)
        self.assertFalse(result["passed"])
        self.assertGreater(result["low_amplitude_splices"], 0)

    def test_low_level_interpolated_pcm_and_single_sample_loss(self):
        # Generated 8 kHz GFSK, bandlimited to the actual 48 kHz tap rate at
        # the measured live level. Padding removes the resampler's endpoint.
        f = [600., 643.75, 600.]
        for phase in np.linspace(0, 2 * np.pi, 33):
            low_f = gaussian_filter1d(np.repeat(f, SYMBOL // 6), 8000 * .012, mode="nearest")
            low_f = np.pad(low_f, (100, 100), mode="edge")
            low = 2188 * np.sin(phase + np.cumsum(2 * np.pi * low_f / 8000))
            x = np.rint(resample_poly(low, 6, 1)[600:-600])
            result = self.measure(x, f)
            self.assertTrue(result["passed"], result["max_step_rad"])
            for pos in (36, SYMBOL, SYMBOL + SYMBOL // 2):
                for bad in (np.delete(x, pos), np.insert(x, pos, x[pos])):
                    self.assertFalse(self.measure(bad, f)["passed"])

    def test_ramps_and_coverage_of_all_79_symbols(self):
        rng = np.random.default_rng(705)
        f = 600 + 6.25 * rng.integers(0, 8, 79)
        x = waveform(f, .37, smooth=True)
        ramp = (1 - np.cos(np.linspace(0, np.pi, FS // 100))) / 2
        x[:len(ramp)] = np.rint(x[:len(ramp)] * ramp)
        x[-len(ramp):] = np.rint(x[-len(ramp):] * ramp[::-1])
        result = self.measure(x, f)
        self.assertTrue(result["passed"], result["max_step_rad"])
        self.assertEqual(len(result["boundaries"]), 78)
        self.assertEqual(len(result["interiors"]), 79)
        excluded = result["endpoint_exclusions"]
        self.assertEqual(result["measured_splices"] + sum(excluded.values()), len(x) - 2 * FIT_SAMPLES + 1)
        self.assertEqual(result["first_frame"], FIT_SAMPLES + excluded["leading_splices"])
        self.assertEqual(result["last_frame"], len(x) - FIT_SAMPLES - excluded["trailing_splices"])
        self.assertLess(sum(excluded.values()), 2 * len(ramp))

    @patch("ft8_tx_check.shutil.which", return_value=None)
    def test_protocol_success_does_not_bypass_required_phase_case(self, _which):
        # A deterministic toy generator matrix exercises the analyser's protocol
        # path without shipping the private app's matrix or any captured output.
        rng = random.Random(705)
        matrix = [rng.getrandbits(91) for _ in range(83)]
        f = 600 + 6.25 * np.array(encode(EXPECTED, matrix))
        x = waveform(f)
        with tempfile.TemporaryDirectory(prefix="ft8-phase-test-") as tmp:
            wav = Path(tmp) / "synthetic.wav"

            def write(signal):
                signal = np.pad(signal, (FS // 5, FS // 5))
                stereo = np.column_stack((signal, np.zeros(len(signal)))).astype("<i2")
                with wave.open(str(wav), "wb") as w:
                    w.setparams((2, 2, FS, 0, "NONE", "not compressed"))
                    w.writeframes(stereo.tobytes())

            write(x)
            result = analyse(wav, matrix, 0)
            self.assertEqual(result["symbols_matching"], 79)
            self.assertTrue(result["phase"]["passed"])
            # Formerly the longest stable run hid this within-symbol sample loss.
            write(np.delete(x, 17 * SYMBOL + SYMBOL // 2))
            with self.assertRaises(PhaseContinuityError) as caught:
                analyse(wav, matrix, 0)
            result = caught.exception.result
            self.assertEqual(result["symbols_matching"], 79)
            self.assertFalse(result["phase"]["passed"])

    def test_default_ten_capture_case_retains_failure_and_finishes_series(self):
        with tempfile.TemporaryDirectory(prefix="ft8-repeat-test-") as tmp:
            root = Path(tmp)
            # Placeholders are never executed or decoded: all VM/SD operations
            # are mocked at their process boundary. Exercise the actual CLI loop.
            for name in ("flash.bin", "fpga-flash.bin", "FT8.APP"):
                (root / name).write_bytes(b"synthetic test placeholder")
            out = root / "out"
            capture = 0

            def transmit(*_args):
                nonlocal capture
                capture += 1
                phase = dict(passed=capture != 3, max_step_rad=.25 if capture == 3 else .001,
                             frame=12345, limit_rad=PHASE_LIMIT_RAD, low_amplitude_splices=0)
                result = dict(message=EXPECTED, phase=phase)
                if capture == 3:
                    raise PhaseContinuityError(result)
                return result

            args = ["ft8_tx_check.py", "--firmware", str(root), "--apps", str(root),
                    "--out", str(out)]
            with (patch("sys.argv", args), patch("ft8_tx_check.generator", return_value=[]),
                  patch("ft8_tx_check.make_cq"), patch("ft8_tx_check.build_sdcard.build"),
                  patch("ft8_tx_check.Radio") as radio,
                  patch("ft8_tx_check.transmit", side_effect=transmit),
                  contextlib.redirect_stdout(io.StringIO())):
                self.assertEqual(main(), 1)
            self.assertEqual(radio.call_count, 10)
            self.assertEqual(radio.return_value.close.call_count, 10)
            summary = json.loads((out / "result.json").read_text())
            self.assertEqual(len(summary["captures"]), 10)
            self.assertEqual(summary["consecutive_passes"], 7)
            self.assertFalse(summary["passed"])
            failed = json.loads((out / "capture-03/result.json").read_text())
            self.assertEqual(failed["phase"]["max_step_rad"], .25)
            self.assertFalse(failed["passed"])
            self.assertTrue((out / "capture-10/result.json").is_file())


if __name__ == "__main__":
    unittest.main()
