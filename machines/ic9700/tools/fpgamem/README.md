# Cyclone V M10K layout verification harness

MIT licensed; see [LICENSE](LICENSE). This directory contains only synthetic,
width-seeded reference ROMs and generic Cyclone V layout hypotheses. It needs
Python 3.10+ and the standard library. There is no network access, firmware input,
QEMU run, or dependency installation in this pipeline.

The harness generates ROM contents, supplies five reference projects targeting
`5CEFA9F23I7`, and compares physical grids against those contents. **The workstation runs
Quartus and Mistral and owns the Mistral-to-grid adapter.** Neither tool nor the
adapter is required for the offline tests.

## Generate and test (any host)

From the repository root:

```sh
cd machines/ic9700/tools/fpgamem
python3 gen_init.py
python3 -m unittest -v
```

Or run the tests from the root with:

```sh
python3 -m unittest discover -s machines/ic9700/tools/fpgamem -p test_fpgamem.py -v
```

`gen_init.py --width 5 --out-dir /path/to/work` generates only that width.
By default it writes all six `init_w<W>.hex` / `truth_w<W>.json` pairs into the
current directory. Generated inputs and Quartus outputs are ignored by Git.
Regenerate them on the workstation using the committed generator.

The `.hex` files are **Verilog `$readmemh` text**, one unsigned, zero-padded word
per line starting at address zero; they are not colon-record Intel HEX files.
The JSON shape is `{"width": W, "depth": D, "words": [...]}` with decimal integers.

The PRNG starts with unsigned state `W`. Each 32-bit draw adds `0x9e3779b9`
modulo 2^32, then applies xor-shift 16, multiply `0x21f0aaad`, xor-shift 15,
multiply `0x735a2d97`, xor-shift 15 (both multiplies modulo 2^32). Each word
consumes **two draws**, low 32 bits first, then high 32 bits, and masks to W bits.
This rule also applies to widths below 32. The verifier regenerates the pattern
to reject a stale or altered truth file. The width-1 test confirms that all 32
across-row signatures are distinct and nonconstant.

## Compile and decode (workstation only)

Each `rom_w<W>.qpf` / `.qsf` project uses the matching Verilog top and init file.
Run Quartus from this directory so `$readmemh` resolves the init file correctly.
All projects have a fixed fitter seed of 1 and a 20 ns clock constraint in
`rom.sdc`. Addresses and outputs use virtual pins; Quartus chooses the physical
clock pin. These are reference bitstreams for decoding, not board images to load.

| Width | Depth | Address bits | Expected M10Ks |
| ---: | ---: | ---: | ---: |
| 40 | 256 | 8 | 1 |
| 20 | 512 | 9 | 1 |
| 10 | 1024 | 10 | 1 |
| 5 | 2048 | 11 | 1 |
| 2 | 4096 | 12 | 1 (solver/generator only) |
| 1 | 8192 | 13 | 1 |

Width 2 is supported by the offline generator and solver; no width-2 Quartus
project or Verilog is added here. Generate `truth_w2.json` with
`python3 gen_init.py --width 2 --out-dir /path/to/work` and supply the matching
synthetic reference grid from the workstation. The compilation loops below still cover
the five committed reference projects.

The address and output are both registered and exposed at top level. A sampled
address passes through the address register and then the registered ROM output.
The memory has `ramstyle = "M10K, no_rw_check"` and an explicit `$readmemh` init.

**Accept a build only if the fitter reports exactly one M10K**, with the intended
port width/depth, and the initialization remains attached to that ROM. Check the
RAM summary / compilation reports for the initialized ROM and the absence of a
ROM-to-logic conversion. The attribute is an inference request; it does not prove
what Quartus implemented. Missing-init warnings, a different resource/mode, or a
zero/constant decode invalidate the reference build. The later grid comparison
must also pass before accepting the layout. Record the Quartus/Mistral versions
and project reports with each grid; a fixed seed does not promise identical
bitstreams between tool versions.

The exact public compilation/conversion commands for all five projects are:

```sh
# In machines/ic9700/tools/fpgamem, with Quartus already on PATH:
set -eu
python3 gen_init.py
for width in 40 20 10 5 1; do
    project="rom_w${width}"
    mkdir -p "run_w${width}"
    quartus_sh --flow compile "$project" > "run_w${width}/quartus.log" 2>&1
    quartus_cpf -c "output_w${width}/${project}.sof" "run_w${width}/${project}.rbf"
done
```

Review `run_w<W>/quartus.log`, `output_w<W>/rom_w<W>.map.rpt`, and
`output_w<W>/rom_w<W>.fit.rpt` for the acceptance checks above before decoding.

Mistral's installed command and its private text format are intentionally outside
this harness. The workstation supplies two local executable wrappers with this **explicit
command contract** (these are not claims about Mistral's native CLI):

* `MISTRAL_DECODE input.rbf` writes the complete decode as text to stdout, using
  device `5CEFA9F23I7` and the workstation's existing Mistral pipeline.
* `MISTRAL_GRID_ADAPTER width depth decode.txt` writes one `grid.json` object to
  stdout. It selects the single initialized M10K, sets `block` to its actual
  Mistral ID, and emits the raw rows without pre-inverting or rearranging them.
  It must reject missing/extra initialized blocks or unsupported decode data.

Point these environment variables at the workstation's wrappers, then run the following
commands after checking the fitter reports. The wrappers must return nonzero on
failure and put diagnostics on stderr. Their implementation stays on the workstation.

```sh
set -eu
: "${MISTRAL_DECODE:?set to the workstation's decoder wrapper executable}"
: "${MISTRAL_GRID_ADAPTER:?set to the workstation's adapter wrapper executable}"
for width in 40 20 10 5 1; do
    case "$width" in
        40) depth=256 ;;
        20) depth=512 ;;
        10) depth=1024 ;;
        5) depth=2048 ;;
        1) depth=8192 ;;
    esac
    run="run_w${width}"
    "$MISTRAL_DECODE" "$run/rom_w${width}.rbf" > "$run/mistral.txt"
    "$MISTRAL_GRID_ADAPTER" "$width" "$depth" "$run/mistral.txt" > "$run/grid.json"
    python3 verify_layout.py "$run/grid.json" "truth_w${width}.json" \
        --summary "$run/summary.json"
done
```

`set -e` stops at the first failed verification; the remaining grids can be
verified individually with the same command. No actual Quartus or Mistral build
has been run as part of the host-only harness tests.

## Grid contract and verdicts

The adapter emits an object with exactly this meaning (additional metadata is
allowed):

```text
device:     "5CEFA9F23I7"
block:      nonempty string identifying the selected M10K
width:      40, 20, 10, 5, 2, or 1, matching truth
depth:      256, 512, 1024, 2048, 4096, or 8192, respectively
phys_rows:  256
phys_cols:  40
inverted:   true
rows:       256 integers in [0, 2^40); rows[r] bit c is physical column c
```

The files must be strict JSON (no comments). `inverted: true` describes the raw
storage polarity: logical init bit = raw bit XOR 1. Empty cells must be raw one.
The verifier checks all 10,240 physical cells, including the 2,048 unused cells
at widths 1 and 2. It rejects wrong dimensions, wrong device/width, non-integer cells,
wrong polarity metadata, and a truth file inconsistent with the generator.

```sh
python3 verify_layout.py run_w20/grid.json truth_w20.json --summary run_w20/summary.json
```

Text verdicts go to stdout and structured JSON goes to `--summary`; by default
the summary is beside the grid with suffix `.summary.json`. Exit codes are
`0` = PASS, `1` = layout FAIL, `2` = malformed input or I/O error. A successful
alternative is an overall PASS with its layout name and the primary error count.
Failures include raw-bit mismatch examples with zero-based row and column.

## Named-candidate fast path

For word address `a`, bit `b`, the primary mappings are:

| W | Row | Column |
| ---: | --- | --- |
| 40 | `a` | `4*(b % 10) + b//10` |
| 20 | `a >> 1` | `4*(b % 10) + 2*(b//10) + (a & 1)` |
| 10 | `a >> 2` | `4*b + (a & 3)` |
| 5 | `a >> 3` | `4*(b + 5*((a>>2)&1)) + (a & 3)` |
| 1 | `a >> 5` | recovered from the 32 address-low signatures |

The workstation reported successful reference comparisons for widths 20, 10 (the swapped
address lanes variant), and 1 on 25 Nov; width 5 matched no named candidate.
Synthetic tests validate the harness implementation, not physical silicon.
The verifier first tries the following documented family, stopping at the first
zero-error candidate. Every named candidate keeps the primary row mapping. Here `m = a & 3`, `h = (a>>2)&1`, and
`swap(m) = 2*(m & 1) + (m >> 1)` exchanges the two address-lane bits.

| W | Alternative name | Column |
| ---: | --- | --- |
| 40 | `linear_columns` | `b` |
| 40 | `reversed_lanes` | `4*(b % 10) + 3 - b//10` |
| 10 | `swapped_address_lanes` | `4*b + swap(m)` |
| 10 | `address_major_columns` | `b + 10*m` |
| 5 | `interleaved_groups` | `4*(2*b + h) + m` |
| 5 | `swapped_address_lanes` | `4*(b + 5*h) + swap(m)` |
| 5 | `interleaved_groups_swapped_lanes` | `4*(2*b + h) + swap(m)` |

The notes' proposed width-5 expression `4*b + 20*h + m` is identical to the
primary, so it is not a separate candidate. When no named candidate matches
(including widths 1 and 2, which have none), verification invokes the general
solver. Width 40 can fail either path; a match is never forced.

## General layout recovery

`solve_layout.py` uses a **separable wiring model**:

* Eight selected address bits form a packed row index, least significant bit
  first. An arbitrary shared permutation maps that index to a physical row.
* All remaining address bits form a packed lane index. An arbitrary injective
  table maps `(lane, bit)` to a physical column, consistently across every row.
* The grid contract fixes inversion: logical bit = raw cell XOR 1. Unused cells
  remain raw one. Widths 1 and 2 use 32 columns; other widths use all 40.

This includes every old candidate, any within-row scrambling, swapped row and
lane address bits, row-bit reversals/complements, and arbitrary row order.
It does not assume which columns are used. The old width-1 set
`{0..15, 20..35}` remains an informational comparison in the verifier; a uniquely
recovered different set can pass. The Python compatibility helper
`solve_width1()` retains the old strict used-set hypothesis check.

A single binary image cannot identify an arbitrary per-cell permutation: many
zero cells and many one cells are interchangeable. The model above is therefore
an explicit recovery boundary, rather than a claim to solve unrestricted
mappings. A mapping whose row also depends on the word bit, or whose column
wiring changes between rows, is outside this model. Failure does not rule out
such other wiring.

The solver enumerates every choice of eight row address bits (one partition at
width 40, up to 1,287 at width 1). Row population-count histograms reject
incompatible partitions before expensive work. It first matches exact 256-bit
column signatures in standard row order. If rows are scrambled, joint row and
column color refinement recovers their order: colors count logical-one
neighbors of each previous color, independent of either permutation. It then
matches full column signatures in the recovered row order. Dummy zero columns
account for unused cells. Missing signatures, duplicate signatures, incompatible
color classes, or unresolved row classes are reported with evidence; none is
resolved by choosing an arbitrary match. Multiple viable partitions also fail.

Every accepted mapping is injective, reconstructs all 10,240 raw cells, and has
zero bit errors. A recovered column table with dirty unused cells is reported as
a failed partial recovery, with the unused-cell error count. No truth pattern is
accepted unless it exactly matches `gen_init.py` for its width.

## Mapping output and evidence

The existing CLI and input shapes are unchanged, including for width 2:

```sh
python3 verify_layout.py run_w5/grid.json truth_w5.json --summary run_w5/summary.json
python3 verify_layout.py run_w2/grid.json truth_w2.json --summary run_w2/summary.json
```

Both named and recovered successes include `method` (`named_candidate` or
`general_solver`), `layout`, `used_columns`, and `mapping`. The mapping contains:

* `row_address_bits` and `lane_address_bits`, each least significant first;
* `row_permutation[packed_row]`, the physical row;
* `column_permutation[packed_lane][bit]`, the physical column;
* `row_formula` and `column_formula`, exact expressions in `addr` and `bit`, or
  JSON null when the corresponding permutation table is needed.

For example, `row_address_bits: [3,4,5,6,7,8,9,10]` means packed row
`addr >> 3`; `lane_address_bits: [0,1,2]` means packed lane `addr & 7`.
Together the two tables specify every `(addr, bit) -> (row, col)` cell.
`mapping_cell(mapping, addr, bit)` in `solve_layout.py` evaluates this contract.
Formula detection checks every table entry: it recognizes affine packed-row
permutations modulo 256 and integer linear combinations of address/word-bit
selectors for columns. Text output prints each exact formula when available,
otherwise its full permutation table. JSON always retains both tables.

Named attempts retain `attempts`, `matching_layouts`, `primary_bit_errors`, and
mismatch `examples`. Failed fallback searches retain the primary candidate's
`bit_errors` and examples for compatibility, explicitly labeled with
`bit_error_basis: "named candidate: primary"`; `solver_bit_errors` is null when
no complete mapping exists. Direct general failures have `bit_errors: null`
unless a unique partial mapping identifies unused-cell errors.

General summaries include every `partition_attempts` entry with its rejection
or match evidence, `candidate_columns`, and full `logical_signatures` /
`physical_signatures` (hex, bit r = row r). Top-level signatures use the
recovered row order on success and standard rows on failure. Logical column
slots are `packed_lane * width + bit`. Surviving partitions that fail signature
matching also retain their own evidence. Unresolved row classes contain both
color tables. Ambiguous recovered partitions appear as `matching_mappings`.
Text failures dump this evidence as well. Malformed inputs still produce
`status: "ERROR"` and `reason`.

## Offline evidence and handoff

`test_fpgamem.py` constructs raw grids independently of the solver. It covers
all old named layouts, exact recovery of scrambled row/column wiring and
nonstandard address partitions for **40, 20, 10, 5, 2, 1**, exact width-5
formulas, width-2 unused cells, unsatisfiable width 40, row-dependent column
corruption, absent/ambiguous signatures, malformed contracts, reproducible init
files, and CLI text/JSON/exit codes. All data is synthetic and temporary.

The workstation holds the real width-5 and width-2 reference grids. Run the commands above
against their matching width-seeded truths to resolve the physical layouts.
No Quartus, Mistral, QEMU, firmware, or network is needed by the host tests.
