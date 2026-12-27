# SPDX-License-Identifier: MIT
"""Recover separable M10K row/column wiring from synthetic reference bits.

Eight address bits select a row, through any shared row permutation. The
remaining address bits and the word bit select a column, through any injective
column permutation. Search every choice of row bits; no named layout is used.
A single binary image cannot determine an unrestricted per-cell permutation.
"""

from collections import Counter
from itertools import combinations


ROWS = 256
COLS = 40
MASK = (1 << COLS) - 1


def deposits(bits):
    """Spread each packed integer into the selected address-bit positions."""
    return [sum(((value >> index) & 1) << bit for index, bit in enumerate(bits))
            for value in range(1 << len(bits))]


def logical_matrix(truth, row_bits, lane_bits):
    lanes = deposits(lane_bits)
    width = truth["width"]
    return [[(truth["words"][base | lane] >> bit) & 1
             for lane in lanes for bit in range(width)]
            for base in deposits(row_bits)]


def signatures(matrix):
    return [sum(row[column] << index for index, row in enumerate(matrix))
            for column in range(len(matrix[0]))]


def match_columns(logical, physical):
    left, right = signatures(logical), signatures(physical)
    candidates = [[column for column, other in enumerate(right) if other == sig]
                  for sig in left]
    groups = Counter(left)
    impossible = any(right.count(sig) < count for sig, count in groups.items())
    unique = all(count == 1 and right.count(sig) == 1 for sig, count in groups.items())
    evidence = {"candidate_columns": candidates,
                "logical_signatures": [f"{sig:064x}" for sig in left],
                "physical_signatures": [f"{sig:064x}" for sig in right]}
    if impossible or not unique:
        return None, evidence, "missing" if impossible else "ambiguous"
    return [columns[0] for columns in candidates], evidence, "unique"


def recolor(left, right):
    # Use one palette for both matrices, so equal colors mean equal evidence.
    palette = {key: index for index, key in enumerate(sorted(set(left + right)))}
    return [palette[key] for key in left], [palette[key] for key in right]


def refine_rows(logical, physical):
    """Joint bipartite color refinement, invariant under row/column order.

    Unused columns are padded with zeroes. Their interchangeable colors do not
    create ambiguity in the mapping of actual logical bits. Random reference
    data normally distinguishes every row after one refinement; if it does not,
    retain the unresolved classes as evidence rather than picking a row order.
    """
    logical = [row + [0] * (COLS - len(row)) for row in logical]
    left_rows, right_rows = recolor([sum(row) for row in logical],
                                    [sum(row) for row in physical])
    left_cols, right_cols = recolor([sum(col) for col in zip(*logical)],
                                    [sum(col) for col in zip(*physical)])
    for _ in range(ROWS + COLS):
        if (Counter(left_rows) != Counter(right_rows)
                or Counter(left_cols) != Counter(right_cols)):
            return None, {"reason": "row/column color multiplicities differ"}
        if len(set(left_rows)) == ROWS:
            inverse = {color: row for row, color in enumerate(right_rows)}
            return [inverse[color] for color in left_rows], {}

        def row_keys(matrix, row_colors, col_colors):
            return [(color, tuple(sorted(Counter(col_colors[c] for c, bit in enumerate(row)
                                                  if bit).items())))
                    for row, color in zip(matrix, row_colors)]

        new_left_rows, new_right_rows = recolor(
            row_keys(logical, left_rows, left_cols),
            row_keys(physical, right_rows, right_cols))
        new_left_cols, new_right_cols = recolor(
            row_keys(list(zip(*logical)), left_cols, new_left_rows),
            row_keys(list(zip(*physical)), right_cols, new_right_rows))
        old_counts = (len(set(left_rows)), len(set(left_cols)))
        left_rows, right_rows = new_left_rows, new_right_rows
        left_cols, right_cols = new_left_cols, new_right_cols
        if old_counts == (len(set(left_rows)), len(set(left_cols))):
            # No class split: the refinement reached a fixed point.
            if len(set(left_rows)) < ROWS:
                return None, {"reason": "unresolved row classes", "unresolved": True,
                              "logical_row_colors": left_rows,
                              "physical_row_colors": right_rows}
    raise AssertionError("color refinement did not stabilize")


def packed_expression(bits):
    if not bits:
        return "0"
    if tuple(bits) == tuple(range(bits[0], bits[0] + len(bits))):
        return f"((addr >> {bits[0]}) & {(1 << len(bits)) - 1})"
    return "(" + " + ".join(f"(((addr >> {bit}) & 1) << {index})"
                              for index, bit in enumerate(bits)) + ")"


def describe_mapping(row_bits, lane_bits, row_order, columns, width):
    table = [columns[low:low + width] for low in range(0, len(columns), width)]
    packed_row = packed_expression(row_bits)
    offset = row_order[0]
    multiplier = (row_order[1] - offset) % ROWS
    row_formula = None
    if all(row == (multiplier * index + offset) % ROWS
           for index, row in enumerate(row_order)):
        row_formula = (packed_row if multiplier == 1 and offset == 0 else
                       f"({multiplier}*{packed_row} + {offset}) % 256")

    # An exact integer bit-linear formula covers address swaps and the usual
    # lane/group packing, including non-power-of-two word widths. Never fit a
    # formula approximately: the table remains authoritative.
    variables = [(f"((addr >> {bit}) & 1)", 1 << index, 0)
                 for index, bit in enumerate(lane_bits)]
    variables += [(f"((bit >> {index}) & 1)", 0, 1 << index)
                  for index in range((width - 1).bit_length())]
    constant = table[0][0]
    coefficients = [table[lane][bit] - constant for _, lane, bit in variables]

    def predicted(lane, bit):
        values = [(lane >> index) & 1 for index in range(len(lane_bits))]
        values += [(bit >> index) & 1 for index in range((width - 1).bit_length())]
        return constant + sum(c * v for c, v in zip(coefficients, values))

    column_formula = None
    if all(table[lane][bit] == predicted(lane, bit)
           for lane in range(len(table)) for bit in range(width)):
        terms = [str(constant)] if constant else []
        terms += [f"({coefficient})*{name}"
                  for (name, _, _), coefficient in zip(variables, coefficients)
                  if coefficient]
        column_formula = " + ".join(terms) or "0"
    return {"row_address_bits": list(row_bits), "lane_address_bits": list(lane_bits),
            "row_permutation": row_order, "column_permutation": table,
            "row_formula": row_formula, "column_formula": column_formula}


def mapping_cell(mapping, address, bit):
    row = sum(((address >> source) & 1) << target
              for target, source in enumerate(mapping["row_address_bits"]))
    lane = sum(((address >> source) & 1) << target
               for target, source in enumerate(mapping["lane_address_bits"]))
    return mapping["row_permutation"][row], mapping["column_permutation"][lane][bit]


def mapped_rows(truth, mapping):
    rows = [MASK] * ROWS
    occupied = set()
    for address, word in enumerate(truth["words"]):
        for bit in range(truth["width"]):
            row, column = mapping_cell(mapping, address, bit)
            if (row, column) in occupied:
                raise ValueError("mapping assigns multiple logical bits to a cell")
            occupied.add((row, column))
            if (word >> bit) & 1:
                rows[row] &= ~(1 << column)
    return rows


def solve_layout(truth, actual):
    """Return a verified mapping, or complete search/signature evidence.

    Inputs are validated by verify_layout. Polarity follows the existing raw,
    inverted grid contract. A FAIL means no unique mapping was recovered in the
    documented separable model; it makes no claim about arbitrary cell wiring.
    """
    width, depth = truth["width"], truth["depth"]
    lane_count = depth // ROWS
    lane_size = (lane_count - 1).bit_length()
    address_bits = list(range((depth - 1).bit_length()))
    default_bits = tuple(address_bits[lane_size:])
    partitions = [default_bits] + [bits for bits in combinations(address_bits, 8)
                                   if bits != default_bits]
    physical = [[((row >> col) & 1) ^ 1 for col in range(COLS)] for row in actual]
    physical_weights = Counter(map(sum, physical))
    word_weights = [word.bit_count() for word in truth["words"]]
    attempts, solutions, unresolved = [], [], False
    initial_evidence = {}
    for row_bits in partitions:
        lane_bits = [bit for bit in address_bits if bit not in row_bits]
        bases, lanes = deposits(row_bits), deposits(lane_bits)
        weights = Counter(sum(word_weights[base | lane] for lane in lanes) for base in bases)
        attempt = {"row_address_bits": list(row_bits)}
        # The standard-row signatures are also useful when a corrupt or unused
        # cell prevents the row-weight invariant from matching.
        if row_bits == default_bits or weights == physical_weights:
            logical = logical_matrix(truth, row_bits, lane_bits)
            columns, evidence, column_status = match_columns(logical, physical)
            if row_bits == default_bits:
                initial_evidence = evidence
            if columns is not None:
                row_order = list(range(ROWS))
            elif weights == physical_weights:
                row_order, refinement = refine_rows(logical, physical)
                if row_order is not None:
                    columns, evidence, column_status = match_columns(
                        logical, [physical[row] for row in row_order])
                else:
                    attempt.update(refinement)
                    unresolved |= refinement.get("unresolved", False)
            else:
                row_order = None
            if columns is not None:
                mapping = describe_mapping(row_bits, lane_bits, row_order, columns, width)
                predicted = mapped_rows(truth, mapping)
                errors = sum((left ^ right).bit_count() for left, right in zip(predicted, actual))
                if errors == 0:
                    solutions.append((mapping, evidence))
                    attempt["status"] = "matched"
                else:
                    # Preserve the recovered wiring and unused-cell mismatch.
                    attempt.update(status="unused_cell_mismatch", bit_errors=errors,
                                   mapping=mapping)
            elif weights == physical_weights:
                ambiguous = column_status == "ambiguous"
                unresolved |= ambiguous
                attempt.update(status="unresolved" if attempt.get("unresolved") or ambiguous else "rejected",
                               column_match=column_status, **evidence)
        if weights != physical_weights and attempt.get("status") != "unused_cell_mismatch":
            missing = next(weight for weight, count in sorted(weights.items())
                           if count > physical_weights[weight])
            attempt.update(status="rejected", reason="row weight multiplicities differ",
                           weight=missing, logical_count=weights[missing],
                           physical_count=physical_weights[missing])
        attempts.append(attempt)

    result = {"status": "FAIL", "layout": "recovered_mapping", "method": "general_solver",
              "bit_errors": None, "model": "separable_address_rows_and_lane_bit_columns",
              "partition_attempts": attempts, **initial_evidence}
    if len(solutions) != 1 or unresolved:
        result["reason"] = ("ambiguous or unresolved separable mapping" if solutions or unresolved else
                            "no consistent separable mapping")
        if solutions:
            result["matching_mappings"] = [mapping for mapping, _ in solutions]
        # Retain the useful distinction for a duplicated column signature.
        if any(len(columns) > 1 for columns in initial_evidence["candidate_columns"]):
            result["reason"] += "; ambiguous column signatures"
        partial = [attempt for attempt in attempts
                   if attempt["status"] == "unused_cell_mismatch"]
        if not solutions and not unresolved and len(partial) == 1:
            mapping = partial[0]["mapping"]
            columns = [col for lane in mapping["column_permutation"] for col in lane]
            result.update(mapping=mapping, used_columns=sorted(columns),
                          bit_errors=partial[0]["bit_errors"],
                          reason="unused physical cells are not raw one")
            if width == 1:
                result["permutation"] = columns
        return result
    mapping, evidence = solutions[0]
    columns = [col for lane in mapping["column_permutation"] for col in lane]
    result.update(status="PASS", bit_errors=0, examples=[], mapping=mapping,
                  used_columns=sorted(columns), **evidence)
    if width == 1:
        result["permutation"] = columns
    return result
