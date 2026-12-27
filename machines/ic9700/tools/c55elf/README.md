# C55x boot-table JSON to ELF32

MIT licensed; see [LICENSE](LICENSE). Host-only Python 3.10+ and standard library.
This generic converter contains no Icom DSP bytes, uses no network or QEMU, and
does not parse firmware. **The workstation parses the private boot tables into `bt.json`.**
The workstation then runs this tool separately for the loader and main images.

## Address convention and input

All input addresses and section lengths count **16-bit words**. ELF addresses
and lengths count **bytes**: word address `w` becomes byte address `2*w`.
For example, word address `0xE000` becomes ELF byte address `0x1C000`.
The entry follows the same rule. Each payload word is packed little-endian;
`0x1234` produces bytes `34 12`, independent of the host's byte order.

The following input is entirely synthetic:

```json
{
  "image": "main",
  "word_bits": 16,
  "entry_word": 32,
  "regs": [{"addr": 16, "value": 1234}],
  "sections": [
    {"addr_word": 32, "words": [4660, 43981]},
    {"addr_word": 64, "words": [65535]}
  ]
}
```

`image` is a string label (normally `loader` or `main`), `word_bits` must be 16,
and `entry_word` and `sections` are required. `regs` is optional and defaults to
an empty list. Register `addr` values are also word addresses. Words and register
values must be integers in 0..65535; addresses must be nonnegative integers
whose doubled values fit in ELF32. Booleans, floats, missing fields, and section
ranges extending beyond the 32-bit byte address space are rejected. Unknown
fields are ignored. No restriction to a particular chip's memory map is imposed.

## CLI and sidecar

From this directory:

```sh
python3 bt2elf.py bt.json -o out.elf
python3 bt2elf.py bt.json -o out.elf --machine 0x1234
python3 -m unittest -v
```

From the repository root, run the tests with:

```sh
python3 -m unittest discover -s machines/ic9700/tools/c55elf -p test_c55elf.py -v
```

The sidecar is the **input path with its suffix replaced by `.map.json`**:
`bt.json` produces `bt.map.json` beside the input, regardless of the ELF output
path. Separate `loader.json` and `main.json` inputs produce separate maps.
Existing outputs are overwritten; the input, ELF, and map paths must differ.
Invalid input exits nonzero before either output is written. Successful output
is deterministic for the same input and machine ID, with no embedded paths or
timestamps.

The map includes `image`, `word_bits`, `machine`, `entry_word`, `entry_byte`,
`sections`, and `regs`. Each section records `name`, `addr_word`, `addr_byte`,
`end_byte` (exclusive), `size_words`, and `size_bytes`. Each register write records
`addr_word`, `addr_byte`, and its unchanged 16-bit `value`, in input order.
Register writes are metadata only: the converter does not execute them or turn
them into loadable memory sections.

## ELF layout

* ELF32, little-endian, System V ABI, `ET_EXEC`, entry `2*entry_word`.
* `e_machine` defaults to `EM_NONE` (0): binutils has no C55x machine ID. This is
  an address-correct container for loading and navigation, not native objdump
  instruction decoding. `--machine N` overrides only the header ID; it does not
  translate instructions or change the address convention.
* Each input section becomes `.sec00`, `.sec01`, etc., in input order, with type
  `SHT_PROGBITS`, flags `SHF_ALLOC | SHF_WRITE | SHF_EXECINSTR`, and alignment 2.
  Every section has a matching `PT_LOAD` with equal physical/virtual byte
  addresses, equal file/memory sizes, flags RWX, and alignment 2. Permissions are
  permissive because boot tables do not distinguish code from writable data.
  Gaps are not filled, sections are not merged, and overlapping sections are
  preserved in order; consumers may handle overlaps differently.
* Empty sections retain a zero-size section and segment. An empty section list
  is valid and emits no program headers. The entry need not fall in a section.
* `.symtab` links to `.strtab`. Besides the mandatory null symbol, each section
  has a global `STT_NOTYPE` symbol named `sec_<addr>` (lowercase hexadecimal
  **word** address, without `0x`), whose value is the **byte** address and whose
  size is the payload byte length. Repeated word addresses retain repeated
  symbol names. `_entry` has the entry byte value and size zero; it belongs to
  the first containing nonempty section, or `SHN_ABS` when none contains it.
* `.shstrtab` holds section names. Metadata sections are not loaded. Section
  counts requiring extended ELF numbering and files exceeding ELF32 offsets
  are rejected.

Disassembly, relocation/linking, boot-time hardware initialization, and parsing
the private image remain outside this tool. All automated tests use synthetic
JSON and an independent, small stdlib ELF reader.
