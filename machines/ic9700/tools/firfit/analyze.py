#!/usr/bin/env python3
# SPDX-License-Identifier: MIT
"""Offline, standard-library FIR bank measurements; see README.md for conventions."""

import argparse
import cmath
import json
import math
from pathlib import Path
import sys


MIN_PAD = 4096
DB_FLOOR = -300.0
ALL_PASS_RIPPLE_DB = 0.1


def decode_taps(bank):
    """Accept stored words, and already signed decimal values for convenience."""
    if not isinstance(bank, dict):
        raise ValueError("each bank must be an object")
    if not isinstance(bank.get("id"), str) or not bank["id"].strip():
        raise ValueError("bank.id must be a nonempty string")
    width = bank.get("width")
    if type(width) is not int or width < 1:
        raise ValueError("bank.width must be a positive integer")
    signed = bank.get("signed")
    if type(signed) is not bool:
        raise ValueError("bank.signed must be a boolean")
    taps = bank.get("taps")
    if not isinstance(taps, list) or not taps:
        raise ValueError("bank.taps must be a nonempty array")
    modulus = 1 << width
    sign_bit = modulus >> 1
    minimum = -sign_bit if signed else 0
    decoded = []
    for index, value in enumerate(taps):
        if type(value) is not int or not minimum <= value < modulus:
            raise ValueError(f"bank {bank['id']}: tap {index} outside width-{width} range")
        decoded.append(value - modulus if signed and value >= sign_bit else value)
    return decoded


def dft_magnitudes(taps, pad=MIN_PAD):
    """Return the real-input half DFT, including DC and Nyquist, and its size.

    A radix-2 FFT evaluates the DFT in O(N log N), so dozens of long banks
    remain practical without numpy. Padding never truncates an impulse response.
    """
    if type(pad) is not int or pad < 1:
        raise ValueError("pad must be a positive integer")
    size = 1 << (max(MIN_PAD, pad, len(taps)) - 1).bit_length()
    values = [complex(value) for value in taps] + [0j] * (size - len(taps))
    target = 0
    for index in range(1, size):
        bit = size >> 1
        while target & bit:
            target ^= bit
            bit >>= 1
        target ^= bit
        if index < target:
            values[index], values[target] = values[target], values[index]
    span = 2
    while span <= size:
        half = span // 2
        # Compute each twiddle directly instead of accumulating phase error
        # across thousands of bins, which matters for deep stopband estimates.
        roots = [cmath.exp(-2j * math.pi * offset / span) for offset in range(half)]
        for start in range(0, size, span):
            for offset, root in enumerate(roots):
                left = start + offset
                right = left + half
                even, odd = values[left], root * values[right]
                values[left], values[right] = even + odd, even - odd
        span *= 2
    return [abs(value) for value in values[:size // 2 + 1]], size


def threshold_regions(db, level, size):
    """Above-threshold intervals and genuine crossings, interpolated in dB."""
    regions, edges = [], []
    start = 0.0 if db[0] >= level else None
    for index in range(1, len(db)):
        before, after = db[index - 1], db[index]
        if (before >= level) == (after >= level):
            continue
        crossing = (index - 1 + (level - before) / (after - before)) / size
        edges.append(crossing)
        if after >= level:
            start = crossing
        else:
            regions.append((start, crossing))
            start = None
    if start is not None:
        regions.append((start, 0.5))
    return regions, edges


def classify(db, regions):
    if max(db) - min(db) <= ALL_PASS_RIPPLE_DB:
        return "all-pass"
    if len(regions) == 1:
        low, high = regions[0]
        if low == 0.0 and high < 0.5:
            return "low-pass"
        if low > 0.0 and high == 0.5:
            return "high-pass"
        if low > 0.0 and high < 0.5:
            return "band-pass"
    if len(regions) == 2 and regions[0][0] == 0.0 and regions[-1][1] == 0.5:
        return "band-stop"
    return "other"


def estimate_stopband(db, size):
    """Trim below -6 dB runs to their first local minima beyond transitions.

    Without a specified stopband edge, including the transition would merely
    report 6 dB. First-null regions give a useful, explicitly heuristic estimate.
    Monotone transitions with only an endpoint null have no resolved stopband.
    """
    regions = []
    index = 0
    last = len(db) - 1
    minima = {i for i in range(1, last)
              if db[i] <= db[i - 1] and db[i] <= db[i + 1]
              and (db[i] < db[i - 1] or db[i] < db[i + 1])}
    while index <= last:
        if db[index] >= -6.0:
            index += 1
            continue
        start = index
        while index < last and db[index + 1] < -6.0:
            index += 1
        end = index
        nulls = [i for i in range(start, end + 1) if i in minima]
        low = start if start == 0 else (nulls[0] if nulls else end)
        high = end if end == last else (nulls[-1] if nulls else start)
        if low < high:
            regions.append((low, high))
        index += 1
    if not regions:
        status = "absent" if min(db) >= -6.0 else "unresolved"
        return regions, None, status, False
    worst = max(max(db[low:high + 1]) for low, high in regions)
    return [(low / size, high / size) for low, high in regions], -worst, "estimated", worst <= DB_FLOOR


def frequency(value, sample_rate):
    result = {"cycles_per_sample": value}
    if sample_rate is not None:
        result["hz"] = value * sample_rate
    return result


def frequency_regions(regions, sample_rate):
    return [{"low": frequency(low, sample_rate), "high": frequency(high, sample_rate)}
            for low, high in regions]


def analyze_bank(bank, sample_rate=None, pad=MIN_PAD):
    taps = decode_taps(bank)
    scale = max(abs(value) for value in taps)
    symmetry = ("zero" if scale == 0 else
                "even" if taps == taps[::-1] else
                "odd" if all(a == -b for a, b in zip(taps, reversed(taps))) else "none")
    impulse = [value / scale for value in taps] if scale else [0.0] * len(taps)
    magnitudes, size = dft_magnitudes(impulse, pad)
    result = {
        "id": bank["id"], "width": bank["width"], "signed": bank["signed"],
        "tap_count": len(taps), "symmetry": symmetry,
        "linear_phase": symmetry in ("even", "odd"),
        "coefficient_scale": scale, "dft_size": size,
        "bin_spacing": frequency(1 / size, sample_rate),
        "zero_response": scale == 0,
    }
    if not scale:
        result.update({"classification": "other", "dc_db": None, "nyquist_db": None,
                       "edges_3db": [], "edges_6db": [], "passbands_3db": [],
                       "stopband": {"regions": [], "attenuation_db": None,
                                    "status": "zero-response", "floor_limited": False}})
        return result
    peak = max(magnitudes)
    floor = 10 ** (DB_FLOOR / 20)
    db = [20 * math.log10(max(value / peak, floor)) for value in magnitudes]
    passbands, edges3 = threshold_regions(db, -3.0, size)
    _, edges6 = threshold_regions(db, -6.0, size)
    stops, attenuation, status, limited = estimate_stopband(db, size)
    result.update({
        "classification": classify(db, passbands), "dc_db": db[0], "nyquist_db": db[-1],
        "edges_3db": [frequency(edge, sample_rate) for edge in edges3],
        "edges_6db": [frequency(edge, sample_rate) for edge in edges6],
        "passbands_3db": frequency_regions(passbands, sample_rate),
        "stopband": {"regions": frequency_regions(stops, sample_rate),
                     "attenuation_db": attenuation, "status": status, "floor_limited": limited},
    })
    return result


def analyze_document(document, pad=MIN_PAD):
    if not isinstance(document, dict) or not isinstance(document.get("banks"), list):
        raise ValueError("input must be an object containing a banks array")
    rate = document.get("sample_rate_hz")
    if "sample_rate_hz" in document and (type(rate) not in (int, float)
                                       or not math.isfinite(rate) or rate <= 0):
        raise ValueError("sample_rate_hz must be a finite positive number when present")
    banks, seen = [], set()
    for bank in document["banks"]:
        measured = analyze_bank(bank, rate, pad)
        if measured["id"] in seen:
            raise ValueError(f"duplicate bank id: {measured['id']}")
        seen.add(measured["id"])
        banks.append(measured)
    return {"schema_version": 1, "sample_rate_hz": rate,
            "db_floor": DB_FLOOR, "all_pass_ripple_db": ALL_PASS_RIPPLE_DB,
            "banks": banks}


def format_frequency(value):
    text = f"{value['cycles_per_sample']:.8g} cycles/sample"
    if "hz" in value:
        text += f" ({value['hz']:.8g} Hz)"
    return text


def human_report(summary):
    lines = ["FIR bank analysis (peak = 0 dB; one-sided DFT, DC through Nyquist)"]
    for bank in summary["banks"]:
        lines.append(f"\n{bank['id']}: {bank['classification']}; {bank['tap_count']} taps; "
                     f"symmetry={bank['symmetry']}; linear phase={bank['linear_phase']}")
        lines.append(f"  DFT: {bank['dft_size']} points; bin spacing "
                     f"{format_frequency(bank['bin_spacing'])}")
        if bank["zero_response"]:
            lines.append("  Zero response: peak reference and attenuation are undefined.")
        for level in (3, 6):
            edges = bank[f"edges_{level}db"]
            lines.append(f"  -{level} dB edges: " +
                         (", ".join(format_frequency(edge) for edge in edges) or "none"))
        stop = bank["stopband"]
        if stop["attenuation_db"] is None:
            lines.append(f"  Worst stopband attenuation: n/a ({stop['status']})")
        else:
            bound = ">=" if stop["floor_limited"] else ""
            lines.append(f"  Worst stopband attenuation: {bound}{stop['attenuation_db']:.3f} dB "
                         "below peak (estimated first-null regions)")
            for region in stop["regions"]:
                lines.append(f"    {format_frequency(region['low'])} to "
                             f"{format_frequency(region['high'])}")
        if bank["dc_db"] is not None:
            lines.append(f"  DC: {bank['dc_db']:.3f} dB; Nyquist: {bank['nyquist_db']:.3f} dB")
    return "\n".join(lines)


def main(argv=None):
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("coeffs", type=Path, help="neutral coefficient-bank JSON")
    parser.add_argument("--json", type=Path, dest="json_path", help="write JSON summary")
    parser.add_argument("--pad", type=int, default=MIN_PAD,
                        help="minimum DFT size (rounded up to a power of two, at least 4096)")
    args = parser.parse_args(argv)
    try:
        if args.json_path and args.json_path.resolve() == args.coeffs.resolve():
            raise ValueError("JSON output must differ from coefficient input")
        if args.pad < 1:
            raise ValueError("pad must be a positive integer")
        document = json.loads(args.coeffs.read_text(encoding="utf-8"))
        summary = analyze_document(document, args.pad)
        if args.json_path:
            args.json_path.write_text(json.dumps(summary, indent=2, allow_nan=False) + "\n",
                                      encoding="utf-8")
        print(human_report(summary))
    except (OSError, ValueError, OverflowError) as error:
        print(f"firfit: {error}", file=sys.stderr)
        return 2
    return 0


if __name__ == "__main__":
    sys.exit(main())
