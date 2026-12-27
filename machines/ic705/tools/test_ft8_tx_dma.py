"""Generated RAM and WAV fixtures: transport evidence must cover every frame."""
import json
import tempfile
import unittest
import wave
from pathlib import Path

import numpy as np

from ft8_tx_dma import compare


class DmaTests(unittest.TestCase):
    def fixture(self, root):
        wav = root / "synthetic.wav"
        samples = (np.arange(108 * 2, dtype="<u4") * 7919).reshape(-1, 2)
        rows = []
        for k in range(3):
            ram = (samples[k * 36:(k + 1) * 36] << 16) | 0x1200
            rows.append(dict(guest_ns=1000000 + k * 750000, frame=k * 36,
                             channel=4, set=k % 2, src=0x20000000 + k % 2 * 288,
                             count=288, first_slot=0, first_word=int(ram.flat[0]),
                             ram_hex=ram.astype("<u4").tobytes().hex()))
        self.write_trace(wav, rows)
        with wave.open(str(wav), "wb") as w:
            w.setparams((2, 2, 48000, 0, "NONE", "not compressed"))
            w.writeframes(samples.astype("<u2").tobytes())
        return wav, rows

    def write_trace(self, wav, rows):
        Path(str(wav) + ".dma.jsonl").write_text(
            "".join(json.dumps(row) + "\n" for row in rows))

    def test_exact_samples_and_internal_vs_buffer_boundary_splices(self):
        with tempfile.TemporaryDirectory() as tmp:
            wav, _ = self.fixture(Path(tmp))
            result = compare(wav, [dict(frame=40), dict(frame=36), dict(frame=71)])
            self.assertEqual(result["frames"], 108)
            self.assertEqual(result["mismatch_frames"], 0)
            self.assertEqual(result["ram_pcm_sha256"], result["wav_pcm_sha256"])
            self.assertEqual(result["min_interval_ns"], 750000)
            self.assertEqual(result["max_interval_ns"], 750000)
            self.assertEqual(result["alternation_errors"], 0)
            self.assertEqual([e["within_one_ram_snapshot"] for e in result["events"]],
                             [True, False, False])

    def test_corruption_and_incomplete_trace_are_detected(self):
        with tempfile.TemporaryDirectory() as tmp:
            wav, rows = self.fixture(Path(tmp))
            raw = bytearray(wav.read_bytes())
            raw[44 + 40 * 4] ^= 1
            wav.write_bytes(raw)
            result = compare(wav, [dict(frame=40)])
            self.assertEqual(result["mismatch_frames"], 1)
            self.assertFalse(result["events"][0]["guest_ram_equal"])
            self.assertNotEqual(result["ram_pcm_sha256"], result["wav_pcm_sha256"])
            self.write_trace(wav, rows[:-1])
            with self.assertRaisesRegex(ValueError, "every WAV frame"):
                compare(wav, [])
            self.write_trace(wav, [rows[0], rows[0], rows[2]])
            with self.assertRaisesRegex(ValueError, "incomplete DMA trace"):
                compare(wav, [])

    def test_capture_starting_on_right_slot_preserves_cross_batch_pair(self):
        with tempfile.TemporaryDirectory() as tmp:
            wav, rows = self.fixture(Path(tmp))
            words = np.concatenate([(np.frombuffer(bytes.fromhex(row["ram_hex"]), "<u4") >> 16)
                                    .astype("<u2") for row in rows])
            for k, row in enumerate(rows):
                row.update(first_slot=1, frame=max(0, k * 36 - 1))
            self.write_trace(wav, rows)
            with wave.open(str(wav), "wb") as w:
                w.setparams((2, 2, 48000, 0, "NONE", "not compressed"))
                w.writeframes(words[1:-1].tobytes())
            result = compare(wav, [dict(frame=35), dict(frame=40)])
            self.assertEqual(result["frames"], 107)
            self.assertEqual(result["mismatch_frames"], 0)
            self.assertEqual(result["initial_skipped_words"], 1)
            self.assertEqual(result["trailing_pending_words"], 1)
            edge, internal = result["events"]
            self.assertFalse(edge["within_one_ram_snapshot"])
            self.assertEqual(len(edge["phase_window_dma"]), 2)
            self.assertEqual(edge["source_word_index"], 71)
            self.assertEqual(edge["dma"]["guest_ns"], 1000000)
            self.assertEqual(edge["emitted_guest_ns"], 1750000)
            self.assertTrue(internal["within_one_ram_snapshot"])
            self.assertEqual(len(internal["phase_window_dma"]), 1)
            right = compare(wav, [dict(frame=35)], channel=1)["events"][0]
            self.assertEqual(right["dma"]["guest_ns"], 1750000)
            self.assertEqual(right["source_word_index"], 0)


if __name__ == "__main__":
    unittest.main()
