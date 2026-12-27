# Width-1 memory de-interleaver

This host-only, offline tool uses Python 3's standard library. The code and
synthetic tests are MIT licensed (see [LICENSE](LICENSE)); no Icom memory contents
are included or needed. It does not use QEMU or perform disassembly.

## Storage model and unresolved mapping

The layout being investigated has 224 width-1 M10K blocks, arranged as seven
sets of 32 blocks. Each set represents a 32-bit memory: block `(s, b)` stores bit
`b` of every word in set `s`. At the expected depth of 8192 words, each set yields
32768 bytes, and all seven yield 229376 bytes. The tool accepts any positive set
count and depth, with exactly 32 bits and 32 blocks per set.

For each address `a`, the assembler computes:

```text
word[s][a] = sum(block[s, b].bits[a] << b for b in range(32))
```

Task `emu-9700fpgamem` is resolving the physical block-to-`(set, bit)` assignment
and within-block address order. This tool takes that result as input; it does
not infer either. The producer must supply logical, already de-inverted bits
in the intended word-address order. The CPU ISA and the sets' relative placement
in its address space remain unconfirmed.

## Input

`blocks.json` is a JSON object with these fields:

| Field | Meaning |
| --- | --- |
| `word_bits` | Must be `32`. |
| `sets` | Positive number of sets (expected `7`). |
| `blocks_per_set` | Must be `32`. |
| `depth` | Positive word count per block (expected `8192`). |
| `blocks` | Exactly `sets * blocks_per_set` block objects. |

Each block has `set`, `bit`, and `bits`. Indices start at zero, and `bits` is an
array of exactly `depth` JSON integers, each `0` or `1`. Every `(set, bit)` must
appear exactly once. Boolean and floating-point values are rejected. Input block
list order is irrelevant when the labels are present.

If labels are absent or need replacing, pass `--mapping map.json`. Its format is
a JSON **list**, with one object per input block, in exactly the same list order:

```json
[
  {"set": 3, "bit": 17},
  {"set": 0, "bit": 4}
]
```

This abbreviated example describes the first two input blocks; a seven-set
mapping must contain all 224 entries. Mapping entries override any inline
`set`/`bit` labels. They do not change the address order inside `bits`.

## CLI and output

```sh
python3 machines/ic9700/tools/softcpu/deinterleave.py blocks.json -o outdir
python3 machines/ic9700/tools/softcpu/deinterleave.py blocks.json -o outdir \
  --mapping map.json --order sets.txt --endian little --base 0x10000000
```

Options:

| Option | Meaning |
| --- | --- |
| `-o`, `--output` | Required output directory; created if needed. |
| `--mapping` | Optional per-input-block mapping list described above. |
| `--order` | Text file listing every set index once, in concatenation order. |
| `--endian {little,big}` | Byte packing inside each 32-bit word; default `little`, the expected Nios II endianness. |
| `--base` | Non-negative decimal or `0x` load address recorded in the map; default `0`. |

For example, `sets.txt` can contain:

```text
# Speculative placement: each index must occur exactly once.
6 2 4 0 5 1 3
```

Whitespace separates indices; blank lines and `#` comments are allowed. Without
`--order`, concatenation uses **ascending set index** (`0 1 2 3 4 5 6` for seven
sets). This is a convention, not a claim about CPU address placement.

The output directory receives:

- `set0.bin` through `setN.bin`, where `N = sets - 1`: consecutive words in input
  address order, packed with the selected byte endianness. Filenames always
  refer to the original set indices, regardless of `--order`.
- `combined.bin`: complete set images concatenated in the chosen order, without
  gaps, headers or padding.
- `softcpu.map.json`: deterministic metadata with `format_version`, dimensions,
  `endian`, `base`, `order`, a `combined` object, and a `sets` list sorted by set
  index. Each set entry records its filename, `size_bytes`, `combined_offset`,
  `combined_end_exclusive`, `load_address` and `load_end_exclusive`.

All map addresses, offsets and sizes are JSON integers measured in **bytes**.
Ranges are half-open: `[combined_offset, combined_end_exclusive)` in
`combined.bin`, and `[load_address, load_end_exclusive)` at the requested load
address. A set's load address is `base + combined_offset`; the combined entry
also records its total size and load range. `--base` changes metadata only.
Each standalone set image begins at file offset zero.

Existing output filenames are overwritten. All inputs are validated before any
output is created or changed. Invalid JSON, missing/duplicate/out-of-range
labels, wrong block counts, invalid order and inconsistent depths produce a
clear error on stderr with exit status 2. Successful runs return 0. File I/O
errors also return 2; an interrupted or failed write may leave partial outputs,
so use a fresh directory for each real run.

## Synthetic verification

From this directory:

```sh
python3 -m unittest -v
```

Or from the repository root:

```sh
python3 -m unittest discover -s machines/ic9700/tools/softcpu -v
```

Tests split a known synthetic 32-bit instruction sequence, walking bits and
set/address markers into 224 one-bit blocks, then invoke the CLI and compare
every output byte against independently packed source words. They cover both
endiannesses, full 8192-word depth, scrambled inline and external mappings,
mapping precedence, custom order and base, map ranges, deterministic reruns,
and invalid inputs. Temporary files are removed automatically.

## Handoff to the workstation

After `emu-9700fpgamem` settles the width-1 layout, the workstation can emit the real neutral
`blocks.json` and mapping and run this tool where the blocks live. Keep those
inputs and resulting images outside the repository.

The suggested next step there, if Nios II is confirmed, is:

```sh
nios2-elf-objdump -b binary -m nios2 -D outdir/set0.bin
```

Repeat for the other sets, or inspect `combined.bin` once placement is known.
Use a binutils build with the `nios2` target enabled; a host `objdump` may not
include it. `nios2-elf-objdump -i` lists that build's supported targets. For a
known load address, add `--adjust-vma=0xADDR` (use the individual set's
`load_address` from the sidecar). Disassembly, ISA identification and deriving
the mapping are outside this deliverable.
