# SPDX-License-Identifier: MIT
"""Offline tests: python3 -m unittest -v (from this directory)."""

import copy
import json
from pathlib import Path
import random
import subprocess
import sys
import tempfile
import unittest

import gen_init
import verify_layout as layout
from solve_layout import mapped_rows, mapping_cell, solve_layout


HERE = Path(__file__).resolve().parent
USED = list(range(16)) + list(range(20, 36))
SCRAMBLED = [USED[(13 * low + 7) % 32] for low in range(32)]


def synthetic_grid(truth, variant="primary", permutation=SCRAMBLED):
    """Independent inverse construction: visit physical cells, not logical words.

    Do not call the verifier's cell()/predict_rows(): a round trip using the same
    mapping in both directions would miss errors in those functions.
    """
    width = truth["width"]
    rows = []
    for row in range(256):
        raw = 0
        for column in range(40):
            group, lane = divmod(column, 4)
            if width == 40:
                address = row
                bit = lane * 10 + group
                if variant == "linear_columns":
                    bit = column
                elif variant == "reversed_lanes":
                    bit = (3 - lane) * 10 + group
            elif width == 20:
                address, bit = 2 * row + lane % 2, group + 10 * (lane // 2)
            elif width == 10:
                address, bit = 4 * row + lane, group
                if variant == "swapped_address_lanes":
                    address = 4 * row + 2 * (lane % 2) + lane // 2
                elif variant == "address_major_columns":
                    address, bit = 4 * row + column // 10, column % 10
            elif width == 5:
                half, bit = divmod(group, 5)
                if "interleaved" in variant:
                    bit, half = divmod(group, 2)
                if "swapped" in variant:
                    lane = 2 * (lane % 2) + lane // 2
                address = 8 * row + 4 * half + lane
            elif width == 2:
                bit, low = divmod(column, 20)
                if low >= 16:
                    raw |= 1 << column
                    continue
                address = 16 * row + low
            else:
                if column not in permutation:
                    raw |= 1 << column
                    continue
                address, bit = 32 * row + permutation.index(column), 0
            logical_bit = (truth["words"][address] >> bit) & 1
            raw |= (logical_bit ^ 1) << column
        rows.append(raw)
    return {"device": "5CEFA9F23I7", "block": "synthetic-only",
            "width": width, "depth": truth["depth"], "phys_rows": 256,
            "phys_cols": 40, "inverted": True, "rows": rows}


def scrambled_grid(truth, row_bits, row_order, columns):
    """Construct a fixture directly, without any solver mapping helpers."""
    address_bits = range((truth["depth"] - 1).bit_length())
    lane_bits = [bit for bit in address_bits if bit not in row_bits]
    rows = [(1 << 40) - 1 for _ in range(256)]
    for address, word in enumerate(truth["words"]):
        packed_row = sum(((address >> bit) & 1) * (2 ** index)
                         for index, bit in enumerate(row_bits))
        lane = sum(((address >> bit) & 1) * (2 ** index)
                   for index, bit in enumerate(lane_bits))
        for bit in range(truth["width"]):
            if word & (1 << bit):
                rows[row_order[packed_row]] ^= 1 << columns[lane][bit]
    return {"device": "5CEFA9F23I7", "block": "scrambled-synthetic-only",
            "width": truth["width"], "depth": truth["depth"], "phys_rows": 256,
            "phys_cols": 40, "inverted": True, "rows": rows}


class InitTests(unittest.TestCase):
    def test_deterministic_files_and_word_ranges(self):
        with tempfile.TemporaryDirectory() as directory:
            for width, depth in gen_init.DEPTHS.items():
                with self.subTest(width=width):
                    first = gen_init.make_truth(width)
                    self.assertEqual(first, gen_init.make_truth(width))
                    self.assertEqual(first["depth"], depth)
                    self.assertEqual(len(first["words"]), depth)
                    self.assertTrue(all(0 <= word < 1 << width for word in first["words"]))
                    hex_path, truth_path = gen_init.write_init(width, directory)
                    original = (hex_path.read_bytes(), truth_path.read_bytes())
                    gen_init.write_init(width, directory)
                    self.assertEqual(original, (hex_path.read_bytes(), truth_path.read_bytes()))
                    lines = hex_path.read_text().splitlines()
                    self.assertTrue(all(len(line) == (width + 3) // 4 for line in lines))
                    self.assertEqual([int(line, 16) for line in lines], first["words"])
                    self.assertEqual(json.loads(truth_path.read_text()), first)

    def test_width1_signatures_are_distinct_and_nonconstant(self):
        words = gen_init.make_truth(1)["words"]
        signatures = [tuple(words[32 * row + low] for row in range(256))
                      for low in range(32)]
        self.assertEqual(len(set(signatures)), 32)
        self.assertTrue(all(set(signature) == {0, 1} for signature in signatures))


class LayoutTests(unittest.TestCase):
    def test_all_primary_mappings(self):
        for width in gen_init.DEPTHS:
            with self.subTest(width=width):
                truth = gen_init.make_truth(width)
                grid = synthetic_grid(truth)
                summary = layout.verify(grid, truth)
                self.assertEqual(summary["status"], "PASS")
                self.assertEqual(summary["bit_errors"], 0)
                self.assertEqual(mapped_rows(truth, summary["mapping"]), grid["rows"])
                if width != 2:
                    permutation = SCRAMBLED if width == 1 else None
                    self.assertEqual(layout.predict_rows(truth, permutation=permutation), grid["rows"])
                if width == 1:
                    self.assertEqual(summary["permutation"], SCRAMBLED)
                    self.assertEqual(summary["used_columns"], USED)
                    self.assertTrue(summary["used_column_set_matches"])
                elif width != 2:
                    self.assertEqual(summary["layout"], "primary")
                    self.assertEqual(summary["method"], "named_candidate")
                else:
                    self.assertEqual(summary["method"], "general_solver")

    def test_nonprimary_width5_identified(self):
        truth = gen_init.make_truth(5)
        summary = layout.verify(synthetic_grid(truth, "interleaved_groups"), truth)
        self.assertEqual(summary["status"], "PASS")
        self.assertGreater(summary["primary_bit_errors"], 0)
        self.assertEqual(summary["matching_layouts"], ["interleaved_groups"])
        self.assertEqual(summary["bit_errors"], 0)

    def test_other_candidate_mappings_identified(self):
        for width, variants in layout.VARIANTS.items():
            for variant in variants[1:]:
                with self.subTest(width=width, variant=variant):
                    truth = gen_init.make_truth(width)
                    grid = synthetic_grid(truth, variant)
                    summary = layout.verify(grid, truth)
                    self.assertEqual(summary["status"], "PASS")
                    self.assertEqual(summary["matching_layouts"], [variant])
                    self.assertEqual(layout.predict_rows(truth, variant), grid["rows"])

    def test_bit_errors_counted_and_located(self):
        for width in (40, 20, 10, 5):
            with self.subTest(width=width):
                truth = gen_init.make_truth(width)
                grid = synthetic_grid(truth)
                grid["rows"][7] ^= (1 << 3) | (1 << 39)
                grid["rows"][255] ^= 1 << 12
                summary = layout.verify(grid, truth)
                self.assertEqual(summary["status"], "FAIL")
                self.assertEqual(summary["bit_errors"], 3)
                self.assertEqual([(e["row"], e["column"]) for e in summary["examples"]],
                                 [(7, 3), (7, 39), (255, 12)])
                self.assertEqual(summary["matching_layouts"], [])

    def test_width1_requires_one_permutation_across_all_rows(self):
        truth = gen_init.make_truth(1)
        grid = synthetic_grid(truth)
        grid["rows"][255] ^= 1 << SCRAMBLED[0]
        summary = layout.verify(grid, truth)
        self.assertEqual(summary["status"], "FAIL")
        self.assertIn("no consistent", summary["reason"])
        self.assertEqual(summary["candidate_columns"][0], [])
        self.assertEqual(len(summary["physical_signatures"]), 40)

    def test_width1_rejects_wrong_used_column_set(self):
        truth = gen_init.make_truth(1)
        wrong = [16 if column == 0 else column for column in SCRAMBLED]
        grid = synthetic_grid(truth, permutation=wrong)
        summary = layout.solve_width1(truth, grid["rows"])
        self.assertEqual(summary["permutation"], wrong)
        self.assertEqual(summary["bit_errors"], 0)
        self.assertFalse(summary["used_column_set_matches"])
        self.assertEqual(summary["status"], "FAIL")
        # The general verifier reports the recovered set without enforcing the
        # old hypothesis; the compatibility helper above still enforces it.
        general = layout.verify(grid, truth)
        self.assertEqual(general["status"], "PASS")
        self.assertFalse(general["used_column_set_matches"])

    def test_width1_checks_unused_cells(self):
        truth = gen_init.make_truth(1)
        grid = synthetic_grid(truth)
        grid["rows"][9] ^= 1 << 19
        summary = layout.verify(grid, truth)
        self.assertEqual(summary["permutation"], SCRAMBLED)
        self.assertEqual(summary["status"], "FAIL")
        self.assertEqual(summary["bit_errors"], 1)
        self.assertIn("unused", summary["reason"])

    def test_width1_reports_ambiguity_without_guessing(self):
        truth = gen_init.make_truth(1)
        grid = synthetic_grid(truth)
        # An unused column mirroring a used column gives two possible orders.
        for row in range(256):
            bit = (grid["rows"][row] >> SCRAMBLED[0]) & 1
            grid["rows"][row] = (grid["rows"][row] & ~(1 << 16)) | (bit << 16)
        summary = layout.verify(grid, truth)
        self.assertEqual(summary["status"], "FAIL")
        self.assertIn("ambiguous", summary["reason"])
        self.assertEqual(sorted(summary["candidate_columns"][0]), sorted([16, SCRAMBLED[0]]))
        self.assertNotIn("permutation", summary)

    def test_contract_validation(self):
        truth = gen_init.make_truth(20)
        original = synthetic_grid(truth)
        invalid = {"device": "other", "width": 10, "depth": 256,
                   "phys_rows": 255, "phys_cols": 39, "inverted": False,
                   "block": "", "rows": [0] * 255}
        for field, value in invalid.items():
            with self.subTest(field=field):
                grid = copy.deepcopy(original)
                grid[field] = value
                with self.assertRaises(ValueError):
                    layout.verify(grid, truth)
        for value in (-1, 1 << 40, True, 0.5):
            with self.subTest(row=value):
                grid = copy.deepcopy(original)
                grid["rows"][0] = value
                with self.assertRaises(ValueError):
                    layout.verify(grid, truth)
        for value in (-1, 1 << 20, True, 0.5, truth["words"][0] ^ 1):
            with self.subTest(word=value):
                bad_truth = copy.deepcopy(truth)
                bad_truth["words"][0] = value
                with self.assertRaises(ValueError):
                    layout.verify(original, bad_truth)


class GeneralSolverTests(unittest.TestCase):
    def test_scrambled_mapping_exactly_recovered_for_every_width(self):
        # Deliberately include address bits formerly assumed to be row bits in
        # the lane selector. Neither physical row nor column order is preserved.
        lane_choices = {40: [], 20: [4], 10: [1, 5], 5: [0, 4, 9],
                        2: [0, 2, 6, 10], 1: [0, 2, 4, 8, 12]}
        for width, selected_lanes in lane_choices.items():
            with self.subTest(width=width):
                truth = gen_init.make_truth(width)
                row_bits = [bit for bit in range((truth["depth"] - 1).bit_length())
                            if bit not in selected_lanes]
                rng = random.Random(9700 + width)
                row_order = list(range(256))
                rng.shuffle(row_order)
                shuffled = list(range(40))
                rng.shuffle(shuffled)
                lanes = truth["depth"] // 256
                columns = [shuffled[lane * width:(lane + 1) * width] for lane in range(lanes)]
                grid = scrambled_grid(truth, row_bits, row_order, columns)
                result = layout.verify(grid, truth)
                self.assertEqual(result["status"], "PASS", result.get("reason"))
                self.assertEqual(result["method"], "general_solver")
                self.assertEqual(result["bit_errors"], 0)
                mapping = result["mapping"]
                self.assertEqual(mapping["row_address_bits"], row_bits)
                self.assertEqual(mapping["lane_address_bits"], selected_lanes)
                self.assertEqual(mapping["row_permutation"], row_order)
                self.assertEqual(mapping["column_permutation"], columns)
                self.assertEqual(result["used_columns"], sorted(shuffled[:width * lanes]))
                self.assertEqual(mapped_rows(truth, mapping), grid["rows"])
                self.assertIsNone(mapping["row_formula"])
                self.assertIsNone(mapping["column_formula"])

    def test_width5_formula_is_exact_at_every_logical_bit(self):
        truth = gen_init.make_truth(5)
        row_order = [(73 * row + 19) % 256 for row in range(256)]
        columns = [[8 * bit + (lane >> 1) + 4 * (lane & 1)
                    for bit in range(5)] for lane in range(8)]
        grid = scrambled_grid(truth, list(range(3, 11)), row_order, columns)
        result = layout.verify(grid, truth)
        self.assertEqual(result["status"], "PASS")
        self.assertEqual(result["method"], "general_solver")
        mapping = result["mapping"]
        self.assertIsNotNone(mapping["row_formula"])
        self.assertIsNotNone(mapping["column_formula"])
        for address in range(2048):
            for bit in range(5):
                variables = {"addr": address, "bit": bit}
                row = eval(mapping["row_formula"], {"__builtins__": {}}, variables)
                col = eval(mapping["column_formula"], {"__builtins__": {}}, variables)
                self.assertEqual((row, col), mapping_cell(mapping, address, bit))
        self.assertEqual(mapping["column_permutation"], columns)

    def test_width2_uses_32_arbitrary_columns_and_checks_unused_cells(self):
        truth = gen_init.make_truth(2)
        columns = [[(7 * (2 * lane + bit) + 3) % 40 for bit in range(2)]
                   for lane in range(16)]
        grid = scrambled_grid(truth, list(range(4, 12)), list(range(256)), columns)
        result = solve_layout(truth, grid["rows"])
        self.assertEqual(result["status"], "PASS")
        self.assertEqual(result["mapping"]["column_permutation"], columns)
        self.assertEqual(len(result["used_columns"]), 32)
        unused = next(col for col in range(40) if col not in result["used_columns"])
        grid["rows"][255] ^= 1 << unused
        result = layout.verify(grid, truth)
        self.assertEqual(result["status"], "FAIL")
        self.assertEqual(result["bit_errors"], 1)
        self.assertIn("unused", result["reason"])

    def test_unsatisfiable_width40_reports_evidence(self):
        truth = gen_init.make_truth(40)
        grid = synthetic_grid(truth)
        grid["rows"] = [(1 << 40) - 1] * 256
        result = solve_layout(truth, grid["rows"])
        self.assertEqual(result["status"], "FAIL")
        self.assertIsNone(result["bit_errors"])
        self.assertIn("no consistent", result["reason"])
        self.assertNotIn("mapping", result)
        self.assertEqual(len(result["logical_signatures"]), 40)
        self.assertEqual(len(result["physical_signatures"]), 40)
        self.assertTrue(all(not candidates for candidates in result["candidate_columns"]))
        self.assertEqual(result["partition_attempts"][0]["status"], "rejected")

    def test_row_dependent_column_order_is_not_forced_to_fit(self):
        truth = gen_init.make_truth(5)
        grid = synthetic_grid(truth)
        row = grid["rows"][255]
        zero = next(col for col in range(40) if not row & (1 << col))
        one = next(col for col in range(40) if row & (1 << col))
        grid["rows"][255] ^= (1 << zero) | (1 << one)
        result = solve_layout(truth, grid["rows"])
        self.assertEqual(result["status"], "FAIL")
        self.assertNotIn("mapping", result)
        self.assertTrue(any("physical_signatures" in attempt
                            for attempt in result["partition_attempts"]))


class CliTests(unittest.TestCase):
    def test_general_solver_text_and_explicit_summary(self):
        with tempfile.TemporaryDirectory() as directory:
            work = Path(directory)
            truth = gen_init.make_truth(5)
            columns = [[(11 * (5 * lane + bit) + 3) % 40 for bit in range(5)]
                       for lane in range(8)]
            grid = scrambled_grid(truth, list(range(3, 11)), list(reversed(range(256))), columns)
            grid_path, truth_path = work / "grid.json", work / "truth_w5.json"
            summary_path = work / "result.json"
            grid_path.write_text(json.dumps(grid))
            truth_path.write_text(json.dumps(truth))
            command = [sys.executable, str(HERE / "verify_layout.py"), str(grid_path),
                       str(truth_path), "--summary", str(summary_path)]
            passed = subprocess.run(command, capture_output=True, text=True)
            self.assertEqual(passed.returncode, 0, passed.stderr)
            self.assertIn("method: general_solver", passed.stdout)
            self.assertIn("row =", passed.stdout)
            self.assertIn("packed lane -> columns", passed.stdout)
            self.assertIn("used columns:", passed.stdout)
            result = json.loads(summary_path.read_text())
            self.assertEqual(result["mapping"]["column_permutation"], columns)
            self.assertEqual(result["mapping"]["row_permutation"], list(reversed(range(256))))
            grid["rows"] = [(1 << 40) - 1] * 256
            grid_path.write_text(json.dumps(grid))
            failed = subprocess.run(command, capture_output=True, text=True)
            self.assertEqual(failed.returncode, 1, failed.stderr)
            self.assertIn("Address partition evidence:", failed.stdout)
            self.assertIn("Signature evidence", failed.stdout)
            self.assertEqual(json.loads(summary_path.read_text())["status"], "FAIL")

    def test_files_verdict_summary_and_exit_codes(self):
        with tempfile.TemporaryDirectory() as directory:
            work = Path(directory)
            generated = subprocess.run([sys.executable, str(HERE / "gen_init.py"),
                                        "--out-dir", str(work)], capture_output=True, text=True)
            self.assertEqual(generated.returncode, 0, generated.stderr)
            for width in gen_init.DEPTHS:
                truth_path = work / f"truth_w{width}.json"
                truth = json.loads(truth_path.read_text())
                grid_path = work / f"grid_w{width}.json"
                grid = synthetic_grid(truth)
                grid_path.write_text(json.dumps(grid))
                command = [sys.executable, str(HERE / "verify_layout.py"),
                           str(grid_path), str(truth_path)]
                with self.subTest(width=width):
                    passed = subprocess.run(command, capture_output=True, text=True)
                    self.assertEqual(passed.returncode, 0, passed.stderr)
                    self.assertIn(f"PASS W={width}", passed.stdout)
                    summary_path = grid_path.with_suffix(".summary.json")
                    summary = json.loads(summary_path.read_text())
                    self.assertEqual(summary["status"], "PASS")
                    if width == 1:
                        self.assertEqual(summary["permutation"], SCRAMBLED)
                grid["rows"][0] ^= 1
                grid_path.write_text(json.dumps(grid))
                failed = subprocess.run(command, capture_output=True, text=True)
                self.assertEqual(failed.returncode, 1, failed.stderr)
                self.assertIn("FAIL", failed.stdout)
                grid["inverted"] = False
                grid_path.write_text(json.dumps(grid))
                errored = subprocess.run(command, capture_output=True, text=True)
                self.assertEqual(errored.returncode, 2, errored.stderr)
                self.assertEqual(json.loads(summary_path.read_text())["status"], "ERROR")

    def test_summary_cannot_overwrite_input(self):
        with tempfile.TemporaryDirectory() as directory:
            path = Path(directory) / "input.json"
            path.write_text("{}")
            result = subprocess.run([sys.executable, str(HERE / "verify_layout.py"),
                                     str(path), str(path), "--summary", str(path)],
                                    capture_output=True, text=True)
            self.assertEqual(result.returncode, 2)
            self.assertEqual(path.read_text(), "{}")


if __name__ == "__main__":
    unittest.main()
