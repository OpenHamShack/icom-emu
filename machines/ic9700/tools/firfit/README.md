# FIR coefficient-bank passband analyzer

MIT licensed; see [LICENSE](LICENSE). Python 3.10+ and the standard library only.
This is a generic, offline, host-only DSP tool. It contains no Icom coefficients,
reads no bitstreams, and needs neither QEMU nor a radio. All tests construct
synthetic filters mathematically.

The workstation extracts the private M10K coefficient tables into a neutral `coeffs.json`.
This tool consumes that JSON, treating each bank as an independent FIR impulse
response in natural tap order. Extraction, packing interpretation, and choosing
the correct tap ordering belong to the workstation. Keep extracted coefficient files and
their reports outside Git. The tool does not infer signal-path connections,
decimation, or fixed-point gain.

## Run

From this directory:

```sh
python3 analyze.py /path/to/coeffs.json
python3 analyze.py /path/to/coeffs.json --json /path/to/summary.json --pad 8192
python3 -m unittest -v
```

From the repository root, run just these tests with:

```sh
python3 -m unittest discover -s machines/ic9700/tools/firfit -p test_firfit.py -v
```

The human-readable report always goes to stdout; `--json` additionally writes a
structured summary. Exit codes: 0 success, 2 malformed input, invalid options,
or I/O failure. The tool rejects using the input path as the output path.

## Input contract

Strict JSON, with no comments:

```json
{
  "sample_rate_hz": 48000,
  "banks": [
    {"id": "synthetic-dc-blocker", "width": 16, "signed": true,
     "taps": [1, 65535]},
    {"id": "synthetic-delay", "width": 20, "signed": true,
     "taps": [0, 1, 0]}
  ]
}
```

- `sample_rate_hz` is optional; when present it must be finite and positive.
  Omit it if a bank's actual sample rate is unknown. One supplied rate applies
  to every bank; separately analyze banks running at different rates.
- `banks` is an array (possibly empty). Every bank needs a unique, nonempty
  string `id`, positive integer `width`, boolean `signed`, and nonempty integer
  array `taps`. Additional metadata is ignored.
- Stored words are integers from 0 through `2^width - 1`. For signed banks,
  words with the top bit set decode as `word - 2^width`. Already signed decimal
  values from `-2^(width-1)` through `-1` are also accepted; `[1, -1]` and
  `[1, 65535]` thus describe the same width-16 bank. Out-of-range values are
  rejected rather than silently masked. Unsigned banks accept no negatives.

## Measurement method

1. Decode words and divide the integer coefficients by their largest absolute
   value. This prevents coefficient size from affecting the shape measurement;
   it makes no assumption about a hardware binary point or DC gain. The divisor
   is recorded as `coefficient_scale`.
2. Evaluate `H[k] = sum(h[n] * exp(-j*2*pi*k*n/N))`, using a standard-library
   radix-2 FFT with `cmath` twiddles. This is an O(N log N) evaluation of the DFT,
   without numpy. `N` is the smallest power of two at least as large as **4096**,
   the requested `--pad N`, and the tap count. No taps are truncated. The report
   records the actual DFT size and bin spacing `1/N` cycles/sample. Larger padding
   refines the sampled curve; it does not improve the filter's physical resolution.
3. Retain DC through Nyquist (`k = 0 .. N/2`), because real coefficients give
   conjugate symmetry. Divide magnitude by the largest sampled magnitude, then
   use `20*log10(magnitude/peak)`. Thus the peak is 0 dB, independent of gain.
   Values are floored at -300 dB for finite JSON and readable nulls. This floor
   is a numerical convention, not a claim of 300 dB measurement accuracy.
4. Find all connected intervals at or above -3 dB and -6 dB, interpolating
   crossings linearly between neighboring **dB** samples. `edges_3db` and
   `edges_6db` contain every crossing in ascending frequency order. DC and
   Nyquist are interval boundaries, not edges unless the threshold actually
   crosses there. These are exactly -3 and -6 dB, not -3.0103 or -6.0206 dB.
   A windowed-sinc's nominal ideal cutoff normally corresponds approximately
   to its -6 dB edge; its -3 dB edge lies inside the transition.

Classification is a shape heuristic using the -3 dB intervals:

| Shape | Classification |
| --- | --- |
| Total peak-to-valley ripple at most 0.1 dB over DC through Nyquist | `all-pass` |
| One interval touching only DC | `low-pass` |
| One interval touching only Nyquist | `high-pass` |
| One interval touching neither endpoint | `band-pass` |
| Two intervals, the first touching DC and the second Nyquist | `band-stop` |
| Any other layout | `other` |

Here `all-pass` describes flat magnitude within tolerance; it does not certify
phase. Ripple, broad shelving, multiple lobes, or insufficient frequency sampling
can make these labels ambiguous. Inspect the reported intervals and use a larger
`--pad` for unresolved narrow features.

Symmetry is checked exactly on decoded integers: `even` means `h[n] = h[L-1-n]`,
`odd` means `h[n] = -h[L-1-n]`, and `none` means neither. `linear_phase` records
whether one of those two symmetries holds for the supplied bank. This is a
sufficient test, with no tolerance for coefficient errors. Unequal external zero
padding can hide symmetry about another center; trim such padding on the workstation if
needed. All-zero banks have `symmetry: "zero"`, `classification: "other"`,
`linear_phase: false`, no edges, and undefined dB values represented by `null`.

## Stopband convention

There is no specified stopband boundary in the input. Reporting the largest
magnitude immediately outside a passband would merely measure the transition.
Instead, the tool provides an **estimated first-null stopband**:

- Find each connected run strictly below -6 dB.
- At a run boundary next to a passband, move inward to the first sampled local
  magnitude minimum. A local minimum is no greater than either neighbor and
  strictly smaller than at least one. DC/Nyquist boundaries need no trimming.
- Keep the interval only if it spans at least two bins. For a bounded notch,
  this means the first minimum from either side must leave a nonzero interval.
- Across all retained intervals, the **largest** magnitude gives the worst
  attenuation: `-max(stopband_db)`, a positive number of dB below the peak.

This excludes the transition and includes subsequent sidelobes. It is useful
for windowed-sinc banks, but it is not a specified rejection guarantee. Small
minima or unusual shapes can give unsuitable inferred boundaries. Every retained
region is reported so the choice is reviewable. No minimum or no finite-width
region yields `attenuation_db: null` and status `unresolved`; no below--6 dB run
yields `absent`. In particular, `[1, -1]` has a DC null but a monotone transition,
so its DC dB value is reported and its stopband estimate is unresolved. An
all-zero response uses status `zero-response`. Otherwise status is `estimated`.
`floor_limited: true` means the attenuation is a lower bound set by the dB floor.

## Output and synthetic checks

JSON has `schema_version: 1`, the optional rate (or `null`), the dB floor,
all-pass ripple tolerance, and a `banks` array in input order. Each bank records
its metadata, tap count, coefficient divisor, symmetry, classification, actual
DFT size, bin spacing, DC/Nyquist dB values, both edge lists, -3 dB intervals,
and estimated stopband regions/attenuation/status. Every frequency is an object
with `cycles_per_sample` in `[0, 0.5]`, plus `hz` only when a rate was supplied.
Hz is simply normalized frequency times that rate. Stopband attenuation is a
dimensionless dB value; the associated region boundaries carry frequency units.

The tests generate quantized Hamming-windowed low-pass and band-pass filters,
a DC blocker, a centered delta, and an asymmetric FIR. They also cover band-stop
and comb shapes, signed width-16/20 round trips, unsigned words, zero banks,
padding, interpolated crossings, worst-sidelobe selection, malformed inputs,
deterministic text/JSON CLI output, and FFT agreement with independent direct
DFT samples. No private extraction or actual coefficient-bank analysis is part
of these host tests.
