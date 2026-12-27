# SPDX-License-Identifier: MIT
"""Synthetic FIR tests: python3 -m unittest -v (from this directory)."""

import cmath
import copy
import json
import math
from pathlib import Path
import subprocess
import sys
import tempfile
import unittest

import analyze


HERE = Path(__file__).resolve().parent


def low_pass(cutoff, count=129):
    """Construct a Hamming-windowed ideal low-pass; no external coefficients."""
    taps = []
    for index in range(count):
        time = index - (count - 1) / 2
        ideal = (2 * cutoff if time == 0 else
                 math.sin(2 * math.pi * cutoff * time) / (math.pi * time))
        window = 0.54 - 0.46 * math.cos(2 * math.pi * index / (count - 1))
        taps.append(ideal * window)
    return taps


def band_pass(low=0.16, high=0.30):
    return [b - a for a, b in zip(low_pass(low), low_pass(high))]


def quantized_bank(name, taps, width=16):
    # Independent encoder: map peak coefficient to positive full scale, then
    # store negative values as unsigned two's-complement words of the same width.
    gain = ((1 << (width - 1)) - 1) / max(abs(value) for value in taps)
    integers = [round(value * gain) for value in taps]
    bank = {"id": name, "width": width, "signed": True,
            "taps": [value % (1 << width) for value in integers]}
    return bank, integers


class SyntheticFilters(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        shapes = {"low": low_pass(0.12), "high": [1, -1],
                  "band": band_pass(), "delta": [0] * 8 + [1] + [0] * 8,
                  "asymmetric": [1, 0.25],
                  "stop": [int(index == 64) - value
                           for index, value in enumerate(band_pass())]}
        cls.banks = {name: quantized_bank(name, taps)[0] for name, taps in shapes.items()}
        cls.results = {name: analyze.analyze_bank(bank, 48000)
                       for name, bank in cls.banks.items()}

    def edge_values(self, name, level):
        return [edge["cycles_per_sample"] for edge in self.results[name][f"edges_{level}db"]]

    def test_windowed_sinc_low_pass(self):
        result = self.results["low"]
        self.assertEqual(result["classification"], "low-pass")
        self.assertEqual(result["symmetry"], "even")
        self.assertTrue(result["linear_phase"])
        self.assertEqual(result["tap_count"], 129)
        self.assertAlmostEqual(self.edge_values("low", 6)[0], 0.12, delta=0.001)
        # A windowed sinc is about -6 dB at its ideal cutoff. Its -3 dB edge
        # sits a little inside it; this is a physical transition, not DFT error.
        self.assertAlmostEqual(self.edge_values("low", 3)[0], 0.117, delta=0.002)
        self.assertGreater(result["stopband"]["attenuation_db"], 45)
        edge = result["edges_6db"][0]
        self.assertAlmostEqual(edge["hz"], 48000 * edge["cycles_per_sample"])

    def test_dc_blocker_high_pass(self):
        result = self.results["high"]
        self.assertEqual(result["classification"], "high-pass")
        self.assertEqual(result["symmetry"], "odd")
        self.assertTrue(result["linear_phase"])
        # |1-exp(-j*2*pi*f)| / peak = sin(pi*f), an independent exact answer.
        for level in (3, 6):
            expected = math.asin(10 ** (-level / 20)) / math.pi
            self.assertAlmostEqual(self.edge_values("high", level)[0], expected, delta=2e-6)
        self.assertEqual(result["dc_db"], analyze.DB_FLOOR)
        self.assertAlmostEqual(result["nyquist_db"], 0.0)
        self.assertIsNone(result["stopband"]["attenuation_db"])
        self.assertEqual(result["stopband"]["status"], "unresolved")

    def test_windowed_sinc_band_pass(self):
        result = self.results["band"]
        self.assertEqual(result["classification"], "band-pass")
        self.assertEqual(result["symmetry"], "even")
        for level in (3, 6):
            edges = self.edge_values("band", level)
            self.assertEqual(len(edges), 2)
            for actual, expected in zip(edges, (0.16, 0.30)):
                self.assertAlmostEqual(actual, expected, delta=0.004)
            self.assertAlmostEqual(sum(edges) / 2, 0.23, delta=0.001)
        self.assertEqual(len(result["stopband"]["regions"]), 2)
        self.assertGreater(result["stopband"]["attenuation_db"], 40)

    def test_delta_all_pass(self):
        result = self.results["delta"]
        self.assertEqual(result["classification"], "all-pass")
        self.assertEqual(result["symmetry"], "even")
        self.assertEqual(result["edges_3db"], [])
        self.assertEqual(result["edges_6db"], [])
        self.assertEqual(result["stopband"]["status"], "absent")
        self.assertIsNone(result["stopband"]["attenuation_db"])
        self.assertAlmostEqual(result["dc_db"], 0.0, places=12)
        self.assertAlmostEqual(result["nyquist_db"], 0.0, places=12)

    def test_asymmetric_response(self):
        result = self.results["asymmetric"]
        self.assertEqual(result["symmetry"], "none")
        self.assertFalse(result["linear_phase"])
        self.assertEqual(result["classification"], "low-pass")
        b = analyze.decode_taps(self.banks["asymmetric"])
        ratio = b[1] / b[0]
        expected = math.acos(((1 + ratio) ** 2 * 10 ** (-3 / 10) - 1 - ratio ** 2)
                             / (2 * ratio)) / (2 * math.pi)
        self.assertAlmostEqual(self.edge_values("asymmetric", 3)[0], expected, delta=2e-6)
        self.assertEqual(self.edge_values("asymmetric", 6), [])

    def test_windowed_sinc_band_stop(self):
        self.assertEqual(self.results["stop"]["classification"], "band-stop")
        for level in (3, 6):
            edges = self.edge_values("stop", level)
            self.assertEqual(len(edges), 2)
            for actual, expected in zip(edges, (0.16, 0.30)):
                self.assertAlmostEqual(actual, expected, delta=0.004)
        self.assertGreater(self.results["stop"]["stopband"]["attenuation_db"], 40)

    def test_multiple_passbands_are_other(self):
        # A sparse comb has passbands at both endpoints and in the middle.
        bank, _ = quantized_bank("comb", [1, 0, 0, 0, 1])
        result = analyze.analyze_bank(bank)
        self.assertEqual(result["classification"], "other")
        self.assertEqual(len(result["passbands_3db"]), 3)


class NumericsAndInput(unittest.TestCase):
    def test_quantization_round_trip(self):
        for width in (16, 20):
            for shape in (low_pass(0.12), band_pass(), [1, -1]):
                bank, expected = quantized_bank("roundtrip", shape, width)
                with self.subTest(width=width, count=len(shape)):
                    self.assertEqual(analyze.decode_taps(bank), expected)
                    bank["taps"] = expected
                    self.assertEqual(analyze.decode_taps(bank), expected)
            endpoints = {"id": "limits", "width": width, "signed": True,
                         "taps": [0, (1 << (width - 1)) - 1, 1 << (width - 1), (1 << width) - 1]}
            self.assertEqual(analyze.decode_taps(endpoints),
                             [0, (1 << (width - 1)) - 1, -(1 << (width - 1)), -1])

    def test_unsigned_words(self):
        bank = {"id": "unsigned", "width": 16, "signed": False, "taps": [0, 65535]}
        self.assertEqual(analyze.decode_taps(bank), [0, 65535])
        result = analyze.analyze_bank(bank)
        self.assertEqual(result["classification"], "all-pass")
        self.assertFalse(result["linear_phase"])

    def test_fft_matches_direct_dft(self):
        taps = [0.3, -0.2, 0.1, 0.7, -0.4, 0.05, 0.02]
        magnitudes, size = analyze.dft_magnitudes(taps)
        self.assertEqual(size, 4096)
        self.assertEqual(len(magnitudes), size // 2 + 1)
        for index in (0, 1, 19, 333, 1024, 1701, 2048):
            direct = sum(value * cmath.exp(-2j * math.pi * index * time / size)
                         for time, value in enumerate(taps))
            self.assertAlmostEqual(magnitudes[index], abs(direct), places=12)

    def test_padding_and_no_truncation(self):
        for taps, pad, expected in (([1], 8, 4096), ([1], 5000, 8192),
                                    ([0] * 4096 + [1], 4096, 8192)):
            with self.subTest(count=len(taps), pad=pad):
                values, size = analyze.dft_magnitudes(taps, pad)
                self.assertEqual(size, expected)
                self.assertTrue(all(abs(value - 1) < 1e-12 for value in values))

    def test_crossing_interpolation(self):
        regions, edges = analyze.threshold_regions([0, -2, -4, -8, 0], -3, 8)
        self.assertEqual(edges, [1.5 / 8, 3.625 / 8])
        self.assertEqual(regions, [(0.0, edges[0]), (edges[1], 0.5)])

    def test_stopband_worst_is_largest_sidelobe(self):
        # First minimum is at bin 3, and the worst later sidelobe is -28 dB.
        db = [0, -3, -7, -70, -40, -28, -60, -50, -45]
        regions, attenuation, status, limited = analyze.estimate_stopband(db, 16)
        self.assertEqual(regions, [(3 / 16, 0.5)])
        self.assertEqual(attenuation, 28)
        self.assertEqual(status, "estimated")
        self.assertFalse(limited)

    def test_zero_response_and_normalized_only(self):
        bank = {"id": "zero", "width": 16, "signed": True, "taps": [0] * 7}
        result = analyze.analyze_document({"banks": [bank]})
        measured = result["banks"][0]
        self.assertEqual(measured["classification"], "other")
        self.assertEqual(measured["symmetry"], "zero")
        self.assertTrue(measured["zero_response"])
        self.assertIsNone(measured["dc_db"])
        self.assertNotIn("hz", measured["bin_spacing"])
        json.dumps(result, allow_nan=False)

    def test_malformed_input(self):
        good = {"id": "valid", "width": 16, "signed": True, "taps": [1, -1]}
        for change in ({"width": 0}, {"width": True}, {"signed": 1}, {"id": ""},
                       {"taps": []}, {"taps": [False]}, {"taps": [1.5]},
                       {"taps": [65536]}, {"taps": [-32769]},
                       {"signed": False, "taps": [-1]}):
            with self.subTest(change=change), self.assertRaises(ValueError):
                analyze.analyze_document({"banks": [dict(good, **change)]})
        for document in ([], {}, {"banks": [None]}, {"banks": [good, good]},
                         *({"banks": [], "sample_rate_hz": rate}
                           for rate in (0, -1, True, None, "48000", float("nan"), float("inf")))):
            with self.subTest(document=document), self.assertRaises(ValueError):
                analyze.analyze_document(document)
        for pad in (0, -1, True, 1.5):
            with self.subTest(pad=pad), self.assertRaises(ValueError):
                analyze.dft_magnitudes([1], pad)


class CommandLine(unittest.TestCase):
    def test_reports_and_determinism(self):
        bank, _ = quantized_bank("synthetic-lp", low_pass(0.12))
        original = {"sample_rate_hz": 48000, "banks": [bank]}
        preserved = copy.deepcopy(original)
        with tempfile.TemporaryDirectory() as directory:
            source, output = Path(directory) / "coeffs.json", Path(directory) / "summary.json"
            source.write_text(json.dumps(original), encoding="utf-8")
            command = [sys.executable, str(HERE / "analyze.py"), str(source),
                       "--json", str(output), "--pad", "5000"]
            first = subprocess.run(command, capture_output=True, text=True, check=True)
            serialized = output.read_bytes()
            second = subprocess.run(command, capture_output=True, text=True, check=True)
            self.assertEqual(first.stdout, second.stdout)
            self.assertEqual(serialized, output.read_bytes())
            self.assertEqual(first.stderr, "")
            for fragment in ("low-pass", "129 taps", "8192 points", "Hz", "-6 dB edges"):
                self.assertIn(fragment, first.stdout)
            self.assertEqual(json.loads(serialized), analyze.analyze_document(original, 5000))
            self.assertEqual(original, preserved)
            self.assertEqual(json.loads(source.read_text()), preserved)

    def test_invalid_cli_and_input_preservation(self):
        with tempfile.TemporaryDirectory() as directory:
            source = Path(directory) / "coeffs.json"
            for content, options in (("{", []), ('{"banks": []}', ["--pad", "0"]),
                                     ('{"banks": []}', ["--json", str(source)])):
                source.write_text(content, encoding="utf-8")
                result = subprocess.run([sys.executable, str(HERE / "analyze.py"),
                                         str(source), *options], capture_output=True, text=True)
                self.assertEqual(result.returncode, 2)
                self.assertIn("firfit:", result.stderr)
                self.assertEqual(result.stdout, "")
                self.assertEqual(source.read_text(), content)


if __name__ == "__main__":
    unittest.main()
