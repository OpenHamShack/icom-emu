#!/usr/bin/env python3
# SPDX-License-Identifier: MIT
"""Compare synthetic ROM truth with the workstation's physical M10K grid JSON."""

import argparse
import json
from pathlib import Path
import sys

from gen_init import DEPTHS, make_truth
from solve_layout import describe_mapping, mapped_rows, solve_layout


DEVICE = "5CEFA9F23I7"
PHYS_ROWS = 256
PHYS_COLS = 40
ROW_MASK = (1 << PHYS_COLS) - 1
USED_W1 = tuple(range(16)) + tuple(range(20, 36))
VARIANTS = {
    40: ("primary", "linear_columns", "reversed_lanes"),
    20: ("primary",),
    10: ("primary", "swapped_address_lanes", "address_major_columns"),
    5: ("primary", "interleaved_groups", "swapped_address_lanes",
        "interleaved_groups_swapped_lanes"),
}


def require_int(value, label, low, high):
    # bool is an int subclass, but accepting it hides malformed JSON metadata.
    if type(value) is not int or not low <= value <= high:
        raise ValueError(f"{label} must be an integer in [{low}, {high}]")


def validate_inputs(grid, truth):
    if not isinstance(grid, dict) or not isinstance(truth, dict):
        raise ValueError("grid and truth must be JSON objects")
    width = truth.get("width")
    require_int(width, "truth.width", 1, 40)
    if width not in DEPTHS:
        raise ValueError(f"unsupported width: {width}")
    for obj, label in ((truth, "truth"), (grid, "grid")):
        for key, expected in (("width", width), ("depth", DEPTHS[width])):
            require_int(obj.get(key), f"{label}.{key}", expected, expected)
    if grid.get("device") != DEVICE:
        raise ValueError(f"grid.device must be {DEVICE}")
    if not isinstance(grid.get("block"), str) or not grid["block"].strip():
        raise ValueError("grid.block must be a nonempty string")
    require_int(grid.get("phys_rows"), "grid.phys_rows", PHYS_ROWS, PHYS_ROWS)
    require_int(grid.get("phys_cols"), "grid.phys_cols", PHYS_COLS, PHYS_COLS)
    if grid.get("inverted") is not True:
        raise ValueError("grid.inverted must be true (raw physical storage required)")
    for obj, key, length, limit in ((truth, "words", DEPTHS[width], (1 << width) - 1),
                                    (grid, "rows", PHYS_ROWS, ROW_MASK)):
        values = obj.get(key)
        if not isinstance(values, list) or len(values) != length:
            raise ValueError(f"{key} must be a list of length {length}")
        for index, value in enumerate(values):
            require_int(value, f"{key}[{index}]", 0, limit)
    # A wrong truth file can otherwise make a correct FPGA build look broken.
    if truth["words"] != make_truth(width)["words"]:
        raise ValueError("truth.words does not match the documented PRNG seeded by width")
    return width


def cell(width, address, bit, variant="primary"):
    """Candidate mappings; exploratory variants are not silicon claims."""
    if width not in VARIANTS or variant not in VARIANTS[width]:
        raise ValueError(f"unsupported mapping: W={width}, {variant}")
    if width == 40:
        column = 4 * (bit % 10) + bit // 10
        if variant == "linear_columns":
            column = bit
        elif variant == "reversed_lanes":
            column = 4 * (bit % 10) + 3 - bit // 10
        return address, column
    if width == 20:
        return address >> 1, 4 * (bit % 10) + 2 * (bit // 10) + (address & 1)
    lane = address & 3
    if "swapped" in variant:
        lane = ((lane & 1) << 1) | (lane >> 1)
    if width == 10:
        column = (bit + 10 * lane if variant == "address_major_columns"
                  else 4 * bit + lane)
        return address >> 2, column
    half = (address >> 2) & 1
    # 4*(bit+5*half) and 4*bit+20*half are the same primary mapping.
    group = 2 * bit + half if "interleaved" in variant else bit + 5 * half
    return address >> 3, 4 * group + lane


def predict_rows(truth, variant="primary", permutation=None):
    """Return raw, inverted rows, leaving unused cells at raw one."""
    width = truth["width"]
    if width == 1:
        if (permutation is None or len(permutation) != 32
                or any(type(col) is not int or not 0 <= col < 40 for col in permutation)
                or len(set(permutation)) != 32):
            raise ValueError("width 1 needs 32 distinct physical columns")
    rows = [ROW_MASK] * PHYS_ROWS
    for address, word in enumerate(truth["words"]):
        for bit in range(width):
            row, column = ((address >> 5, permutation[address & 31]) if width == 1
                           else cell(width, address, bit, variant))
            if (word >> bit) & 1:
                rows[row] &= ~(1 << column)
    return rows


def diff_rows(predicted, actual, limit=8):
    errors = 0
    examples = []
    for row, (expected, observed) in enumerate(zip(predicted, actual)):
        delta = expected ^ observed
        errors += delta.bit_count()
        while delta and len(examples) < limit:
            low = delta & -delta
            column = low.bit_length() - 1
            examples.append({"row": row, "column": column,
                             "expected_raw": (expected >> column) & 1,
                             "actual_raw": (observed >> column) & 1})
            delta ^= low
    return {"bit_errors": errors, "examples": examples}


def solve_width1(truth, actual):
    """Compatibility helper retaining the original used-column hypothesis check."""
    result = solve_layout(truth, actual)
    add_width1_hypothesis(result)
    if result.get("used_column_set_matches") is False:
        result.update(status="FAIL", reason="recovered used-column set differs from the hypothesis")
    return result


def add_width1_hypothesis(result):
    result["expected_used_columns"] = list(USED_W1)
    if "used_columns" in result:
        result["used_column_set_matches"] = result["used_columns"] == list(USED_W1)


def verify(grid, truth):
    width = validate_inputs(grid, truth)
    summary = {"device": DEVICE, "block": grid["block"], "width": width,
               "depth": DEPTHS[width], "inverted": True}
    attempts = []
    for variant in VARIANTS.get(width, ()):
        difference = diff_rows(predict_rows(truth, variant), grid["rows"])
        attempts.append({"layout": variant, **difference})
        if difference["bit_errors"] == 0:
            lane_size = (DEPTHS[width] // PHYS_ROWS - 1).bit_length()
            row_bits = list(range(lane_size, lane_size + 8))
            lane_bits = list(range(lane_size))
            columns = [cell(width, lane, bit, variant)[1]
                       for lane in range(1 << lane_size) for bit in range(width)]
            summary.update(difference, status="PASS", layout=variant,
                           method="named_candidate", used_columns=sorted(columns),
                           mapping=describe_mapping(row_bits, lane_bits, list(range(PHYS_ROWS)),
                                                    columns, width))
            break
    else:
        solved = solve_layout(truth, grid["rows"])
        summary.update(solved)
        if "mapping" in solved:
            summary.update(diff_rows(mapped_rows(truth, solved["mapping"]), grid["rows"]))
        if solved["status"] == "FAIL" and attempts:
            # Keep the old candidate error count available, with its basis
            # explicit: a failed solver has no complete mapping to count against.
            summary["solver_bit_errors"] = solved["bit_errors"]
            summary.update(diff_rows(predict_rows(truth), grid["rows"]),
                           bit_error_basis="named candidate: primary")
    if attempts:
        summary.update(attempts=attempts,
                       matching_layouts=[a["layout"] for a in attempts if a["bit_errors"] == 0],
                       primary_bit_errors=attempts[0]["bit_errors"])
    if width == 1:
        add_width1_hypothesis(summary)
    return summary


def print_verdict(summary):
    print(f"{summary['status']} W={summary.get('width', '?')} "
          f"layout={summary.get('layout', '?')} bit_errors={summary.get('bit_errors')}")
    if "reason" in summary:
        print(summary["reason"])
    for attempt in summary.get("attempts", []):
        print(f"  {attempt['layout']}: {attempt['bit_errors']} bit errors")
        for example in attempt["examples"]:
            print(f"    row={example['row']} col={example['column']}: "
                  f"expected raw {example['expected_raw']}, actual raw {example['actual_raw']}")
    if "method" in summary:
        print(f"  method: {summary['method']}")
    if "bit_error_basis" in summary:
        print(f"  error count basis: {summary['bit_error_basis']}")
    if "mapping" in summary:
        mapping = summary["mapping"]
        print(f"  row address bits (low first): {mapping['row_address_bits']}")
        print(f"  lane address bits (low first): {mapping['lane_address_bits']}")
        if mapping["row_formula"] is not None:
            print(f"  row = {mapping['row_formula']}")
        else:
            print("  packed row -> physical row")
            for row, physical in enumerate(mapping["row_permutation"]):
                print(f"    {row:3d} -> {physical:3d}")
        if mapping["column_formula"] is not None:
            print(f"  col = {mapping['column_formula']}")
        else:
            print("  packed lane -> columns for bit 0, 1, ...")
            for lane, columns in enumerate(mapping["column_permutation"]):
                print(f"    {lane:2d} -> {columns}")
        print(f"  used columns: {summary['used_columns']}")
        if "used_column_set_matches" in summary:
            print(f"  original width-1 used-column hypothesis: "
                  f"{summary['used_column_set_matches']} (informational)")
        for example in summary.get("examples", []):
            print(f"  mismatch: {example}")
    if summary["status"] == "FAIL" and "candidate_columns" in summary:
        print("  Signature evidence for standard rows (bit r = row r):")
        for slot, columns in enumerate(summary["candidate_columns"]):
            print(f"  slot={slot:2d} candidates={columns} "
                  f"signature={summary['logical_signatures'][slot]}")
        for column, signature in enumerate(summary["physical_signatures"]):
            print(f"  column={column:2d} signature={signature}")
        print("  Address partition evidence:")
        for attempt in summary["partition_attempts"]:
            print("  " + json.dumps(attempt, sort_keys=True))
        for mapping in summary.get("matching_mappings", []):
            print("  ambiguous recovered mapping: " + json.dumps(mapping, sort_keys=True))


def main(argv=None):
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("grid", type=Path)
    parser.add_argument("truth", type=Path)
    parser.add_argument("--summary", type=Path,
                        help="JSON output (default: GRID stem + .summary.json)")
    args = parser.parse_args(argv)
    summary_path = args.summary or args.grid.with_suffix(".summary.json")
    if summary_path.resolve() in (args.grid.resolve(), args.truth.resolve()):
        parser.error("summary path must not overwrite either input")
    try:
        grid = json.loads(args.grid.read_text(encoding="utf-8"))
        truth = json.loads(args.truth.read_text(encoding="utf-8"))
        summary = verify(grid, truth)
    except (OSError, ValueError) as error:
        summary = {"status": "ERROR", "reason": str(error)}
    print_verdict(summary)
    try:
        summary_path.write_text(json.dumps(summary, indent=2) + "\n", encoding="utf-8")
    except OSError as error:
        print(f"ERROR writing summary: {error}", file=sys.stderr)
        return 2
    print(f"JSON summary: {summary_path}")
    return {"PASS": 0, "FAIL": 1, "ERROR": 2}[summary["status"]]


if __name__ == "__main__":
    raise SystemExit(main())
