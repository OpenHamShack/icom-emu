# SPDX-License-Identifier: MIT
"""Synthetic tests: python3 -m unittest discover -s machines/ic9700/tools/softcpu -v."""

import copy
import json
from pathlib import Path
import random
import subprocess
import sys
import tempfile
import unittest


SCRIPT = Path(__file__).with_name("deinterleave.py")
# A tiny invented fixture using RISC-V instructions: addi, addi, add, jal.
# This known program does not identify the ISA of any external memory image.
PROGRAM = (0x00500093, 0x00700113, 0x002081B3, 0x0000006F)


def synthetic_blocks(depth=73):
    words = []
    for set_index in range(7):
        prefix = list(PROGRAM) + [0, 0xFFFFFFFF, 0x80000000, 0x01234567]
        # Walking bits expose lane swaps; tagged words expose set/address swaps.
        prefix += [1 << bit for bit in range(32)]
        words.append(prefix + [((set_index + 1) << 24) | (a * 0x010203)
                               for a in range(depth - len(prefix))])
    blocks = [
        {"set": s, "bit": b, "bits": [(word >> b) & 1 for word in words[s]]}
        for s in range(7) for b in range(32)
    ]
    return {"word_bits": 32, "sets": 7, "blocks_per_set": 32,
            "depth": depth, "blocks": blocks}, words


class SoftcpuTests(unittest.TestCase):
    def setUp(self):
        self.temporary = tempfile.TemporaryDirectory(prefix="softcpu-test-")
        self.addCleanup(self.temporary.cleanup)
        self.root = Path(self.temporary.name)
        self.output = self.root / "out"
        self.document, self.words = synthetic_blocks()

    def run_cli(self, document=None, mapping=None, order=None, extra=()):
        source = self.root / "blocks.json"
        source.write_text(json.dumps(self.document if document is None else document),
                          encoding="utf-8")
        command = [sys.executable, str(SCRIPT), str(source), "-o", str(self.output)]
        if mapping is not None:
            path = self.root / "mapping.json"
            path.write_text(json.dumps(mapping), encoding="utf-8")
            command += ["--mapping", str(path)]
        if order is not None:
            path = self.root / "sets.txt"
            path.write_text(order, encoding="utf-8")
            command += ["--order", str(path)]
        return subprocess.run(command + list(extra), capture_output=True, text=True)

    def assert_images(self, endian="little", order=None, base=0):
        order = list(range(7)) if order is None else order
        # The oracle packs source words directly, independently of bit assembly.
        expected = [b"".join(word.to_bytes(4, endian) for word in words)
                    for words in self.words]
        for s in range(7):
            self.assertEqual((self.output / f"set{s}.bin").read_bytes(), expected[s])
        combined = b"".join(expected[s] for s in order)
        self.assertEqual((self.output / "combined.bin").read_bytes(), combined)
        sidecar = json.loads((self.output / "softcpu.map.json").read_text(encoding="utf-8"))
        self.assertEqual(sidecar["endian"], endian)
        self.assertEqual(sidecar["base"], base)
        self.assertEqual(sidecar["order"], order)
        self.assertEqual(sidecar["depth"], len(self.words[0]))
        self.assertEqual(sidecar["combined"], {
            "file": "combined.bin", "size_bytes": len(combined),
            "load_address": base, "load_end_exclusive": base + len(combined),
        })
        self.assertEqual(len(sidecar["sets"]), 7)
        for entry in sidecar["sets"]:
            s = entry["set"]
            size = len(expected[s])
            offset = order.index(s) * size
            self.assertEqual(entry, {
                "set": s, "file": f"set{s}.bin", "size_bytes": size,
                "combined_offset": offset, "combined_end_exclusive": offset + size,
                "load_address": base + offset, "load_end_exclusive": base + offset + size,
            })
        return sidecar

    def assert_rejected(self, message, **kwargs):
        result = self.run_cli(**kwargs)
        self.assertEqual(result.returncode, 2, result.stderr)
        self.assertIn(message, result.stderr)
        self.assertNotIn("Traceback", result.stderr)
        self.assertFalse(self.output.exists())

    def test_round_trip_little_default_and_big(self):
        for extra, endian in (((), "little"), (("--endian", "big"), "big")):
            with self.subTest(endian=endian):
                result = self.run_cli(extra=extra)
                self.assertEqual(result.returncode, 0, result.stderr)
                self.assert_images(endian)

    def test_scrambled_mapping(self):
        random.Random(9700).shuffle(self.document["blocks"])
        mapping = [{"set": block.pop("set"), "bit": block.pop("bit")}
                   for block in self.document["blocks"]]
        result = self.run_cli(mapping=mapping)
        self.assertEqual(result.returncode, 0, result.stderr)
        self.assert_images()
        # Explicit mapping is authoritative even if old inline labels are present.
        for block in self.document["blocks"]:
            block.update(set=0, bit=0)
        result = self.run_cli(mapping=mapping)
        self.assertEqual(result.returncode, 0, result.stderr)
        self.assert_images()

    def test_scrambled_inline_labels(self):
        random.Random(32).shuffle(self.document["blocks"])
        result = self.run_cli()
        self.assertEqual(result.returncode, 0, result.stderr)
        self.assert_images()

    def test_order_base_and_determinism(self):
        order = [6, 2, 4, 0, 5, 1, 3]
        options = {"order": "# chosen placement\n6 2\n4 0 5 1 3 # end\n",
                   "extra": ("--base", "0x10000000", "--endian", "big")}
        result = self.run_cli(**options)
        self.assertEqual(result.returncode, 0, result.stderr)
        self.assert_images("big", order, 0x10000000)
        before = {path.name: path.read_bytes() for path in self.output.iterdir()}
        result = self.run_cli(**options)
        self.assertEqual(result.returncode, 0, result.stderr)
        self.assertEqual(before, {path.name: path.read_bytes() for path in self.output.iterdir()})

    def test_full_block_depth(self):
        self.document, self.words = synthetic_blocks(depth=8192)
        result = self.run_cli()
        self.assertEqual(result.returncode, 0, result.stderr)
        self.assert_images()

    def test_missing_bit(self):
        self.document["blocks"].pop()
        self.assert_rejected("expected 224 blocks, got 223")

    def test_duplicate_bit(self):
        self.document["blocks"][-1].update(set=0, bit=0)
        self.assert_rejected("duplicate (set, bit) (0, 0)")

    def test_short_block(self):
        self.document["blocks"][19]["bits"].pop()
        self.assert_rejected("block 19: expected depth 73, got 72")

    def test_invalid_metadata_and_bits(self):
        cases = [("word_bits", 16, "word_bits must be 32"),
                 ("blocks_per_set", 31, "blocks_per_set must be 32"),
                 ("sets", 0, "sets must be an integer"),
                 ("depth", True, "depth must be an integer")]
        for key, value, message in cases:
            with self.subTest(key=key):
                document = copy.deepcopy(self.document)
                document[key] = value
                self.assert_rejected(message, document=document)
        for value in (2, -1, True, 0.0, "1"):
            with self.subTest(bit=value):
                self.document["blocks"][0]["bits"][0] = value
                self.assert_rejected("bit must be 0 or 1")

    def test_invalid_labels(self):
        for labels, message in (({"set": 7}, "out of range"),
                                ({"bit": 32}, "out of range"),
                                ({"bit": -1}, "bit must be an integer"),
                                ({"set": True}, "set must be an integer")):
            with self.subTest(labels=labels):
                document = copy.deepcopy(self.document)
                document["blocks"][0].update(labels)
                self.assert_rejected(message, document=document)
        del self.document["blocks"][0]["set"]
        self.assert_rejected("set must be an integer")

    def test_invalid_mapping(self):
        for mapping in ([], {}, [{"set": 0, "bit": 0}] * 223):
            with self.subTest(mapping_type=type(mapping).__name__, length=len(mapping)):
                self.assert_rejected("mapping must be a list of 224", mapping=mapping)
        self.assert_rejected("duplicate (set, bit)", mapping=[{"set": 0, "bit": 0}] * 224)

    def test_invalid_order_and_base(self):
        for order in ("0 1 2", "0 1 2 3 4 5 5", "0 1 2 3 4 5 7", "zero"):
            with self.subTest(order=order):
                self.assert_rejected("order must", order=order)
        self.assert_rejected("base must be non-negative", extra=("--base", "-1"))

    def test_malformed_json_and_missing_file(self):
        source = self.root / "bad.json"
        for content in ("{", "[]", "null"):
            with self.subTest(content=content):
                source.write_text(content, encoding="utf-8")
                result = subprocess.run([sys.executable, str(SCRIPT), str(source),
                                         "-o", str(self.output)], capture_output=True, text=True)
                self.assertEqual(result.returncode, 2)
                self.assertNotIn("Traceback", result.stderr)
                self.assertFalse(self.output.exists())
        source.unlink()
        result = subprocess.run([sys.executable, str(SCRIPT), str(source),
                                 "-o", str(self.output)], capture_output=True, text=True)
        self.assertEqual(result.returncode, 2)
        self.assertIn("No such file", result.stderr)


if __name__ == "__main__":
    unittest.main()
