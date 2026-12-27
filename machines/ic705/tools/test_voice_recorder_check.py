#!/usr/bin/env python3
# SPDX-License-Identifier: GPL-2.0-or-later
"""Synthetic checks for the recorder analyser; no Icom bytes or QEMU required."""
import struct
import tempfile
import unittest
import wave
from pathlib import Path

import numpy as np

from voice_recorder_check import analyse


class RecorderAnalysis(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.addCleanup(self.tmp.cleanup)
        self.path = Path(self.tmp.name) / "recording.wav"

    def write(self, hz=1000, level=0.25, rate=8000, seconds=5, pcm=None):
        if pcm is None:
            pcm = level * np.sin(2 * np.pi * hz * np.arange(rate * seconds) / rate)
        with wave.open(str(self.path), "wb") as wav:
            wav.setparams((1, 2, rate, len(pcm), "NONE", "not compressed"))
            wav.writeframes(np.rint(pcm * 32767).astype("<i2").tobytes())

    def test_pcm_with_trailing_info(self):
        self.write(hz=997, level=0.125)
        # Real recordings have non-audio RIFF chunks after data. Do not count
        # their bytes as samples or assume a fixed 44-byte WAV header.
        raw = bytearray(self.path.read_bytes())
        payload = b"INFO" + b"INAM" + struct.pack("<I", 6) + b"test\0\0"
        raw += b"LIST" + struct.pack("<I", len(payload)) + payload
        struct.pack_into("<I", raw, 4, len(raw) - 8)
        self.path.write_bytes(raw)
        result = analyse(self.path, 997, 0.125, 5)
        self.assertEqual(result["frames"], 40000)
        self.assertAlmostEqual(result["frequency_hz"], 997, delta=0.01)
        self.assertAlmostEqual(result["sine_equivalent_peak_fs"], 0.125, delta=0.0001)

    def test_reject_wrong_format_frequency_level_and_duration(self):
        for params in ({"rate": 48000}, {"hz": 1250}, {"level": 0.125}, {"seconds": 2}):
            with self.subTest(params=params):
                self.write(**params)
                with self.assertRaises(ValueError):
                    analyse(self.path, 1000, 0.25, 5)

    def test_reject_interior_silence(self):
        x = 0.25 * np.sin(2 * np.pi * 1000 * np.arange(40000) / 8000)
        x[16000:20000] = 0
        self.write(pcm=x)
        with self.assertRaises(ValueError):
            analyse(self.path, 1000, 0.25, 5)

    def test_sparse_phase_jump_is_reported(self):
        phase = 2 * np.pi * 1000 * np.arange(40000) / 8000
        phase[17000:] += np.pi
        self.write(pcm=0.25 * np.sin(phase))
        result = analyse(self.path, 1000, 0.25, 5)
        self.assertGreater(result["discontinuity_samples"], 0)
        self.assertAlmostEqual(result["sine_equivalent_peak_fs"], 0.25, delta=0.0001)


if __name__ == "__main__":
    unittest.main()
