# fwmod conformance contract (version 1)

Run `emu/.venv/bin/python3 tools/fwmod/conformance/run.py --stock-dir /path/to/ic7300`.
`--report FILE` writes statuses; `--only SUBSTRING` selects cases. Exit status is nonzero
if any case fails. A missing whole-file stock MD5 is **SKIP**, never PASS. Discovery searches
recursively, so both flat directories and `versions/` work. An empty directory exercises
all independent cases and skips every case requiring Icom bytes. No firmware is downloaded.
Discovery hashes are cached for one run by resolved path, size and nanosecond mtime;
selection still uses the whole-file MD5 and observes new or changed files.

`cases.json` is the portable interface, not a list of Python test names. Each case has:

- `id`: unique stable string; `action`: operation defined below.
- `input.stock`: exact `{model, version, container_md5}`; resolve only the user's own file.
  `input.fixture: "synthetic-v1"` instead selects the entirely synthetic fixture below.
- `input.recipes`: ordered recipe descriptions. An `ops` description is a version-1 recipe
  with the supplied operations, default metadata from `make_recipe` in `run.py`, and the
  input's exact identity. Optional `id`, `identity` and `metadata` override these fields.
  A `generator` description names `region`, `gc-tx`, `labels`, `logo` or `loader` and its
  `params`. Logos use `vectors.synthetic_rgba()` (64×32), never OEM artwork.
- `input.preserve`: optional array of `{name, offset, length}` container byte ranges.
  A build compares each range with stock byte for byte and returns `preserved` MD5s
  keyed by name. Expected hashes bind the base loader, font payloads and sealed DSP
  components independently of the editable main-body/asset plan.
- `expected`: recursive subset of the result. Object keys outside that subset are allowed;
  arrays and scalars must match exactly. `refusal` means compare the stable error code.
  `atomic` returns a captured refusal and `unchanged: true` instead of propagating it.

Actions:

| action | result / requirement |
|---|---|
| `build` | apply recipes, seal and decode/verify; result MD5, length, manifest, budget, recipe ids and change count; `length_equals_stock` is a boolean; optional `reads` check planned bytes |
| `cli` | execute the public argument parser and command; verify repack output, manifest, diff and decode/verify, untouched stock revert, or refusal without partial artifacts; `input.kind` selects repack/stock/path/option refusal cases |
| `atomic` | apply all but the last recipe; last must refuse and restore **all spaces**, extensions, changes, recipes and groups |
| `order` | apply recipes forward and reverse; output bytes and budgets must match; recipe list order remains observable |
| `output-path` | attempt the CLI firmware path guard on a repository `tasks/` path without writing it; refuse `E_OUTPUT_PATH` |
| `truncate-codec` | remove the last byte of the synthetic container; refuse `E_CODEC` |
| `mask` | generate a mask from explicit synthetic `width`, `height`, `rgba` hex and optional `target_h`; invalid input refuses `E_PARAMETER` |
| `unknown-stock` | alter synthetic byte zero and request a build without supplying a table; refuse `E_UNKNOWN_FIRMWARE` |
| `validate` | validate `input.recipe` without applying it |
| `validate-table` | load the repository-relative `input.table`, apply path/value `mutations`, validate schema without firmware |
| `capabilities` | full validated `capabilities(stock)` result |
| `table-capabilities` | query declarations for `input.features` without firmware; deliberately distinct from validating a loaded file |
| `factory-capabilities` | synthetic placement example for `input.features`; `factory_assets` moves logo/menu/fonts to factory flash |
| `feature` | require a table for `input.feature`, checking asset placement first |
| `corrupt-seal` | flip bit zero at container `input.offset`, supply matching identity to reach seal validation |
| `profile-padding` | synthetic space `cpu` byte 16 is made nonzero; revalidate region `zero` |
| `table-evidence` | synthetic table claims an incorrect MD5 at CPU `0x1000`, length four; must refuse |
| `feature-evidence` | replace the first stock check's MD5 for `input.feature` with zeros; real release table evidence must refuse |
| `verify-tamper` | change synthetic output byte zero and recompute its valid seal; verification against the unchanged plan must refuse |
| `lzss` | construct bytes, compress, check length/MD5 and exact round trip including consumed length |
| `decode-lzss` | decode `encoded` hex to `length`; compare data MD5 and consumed bytes |
| `probe` | ask the named `input.codec` to recognize the exact stock; return `recognized` |
| `identity` | identify exact stock through the registered codecs and release tables |
| `decode` | validate/decode stock; return identity, hash/length/offset summary, writable-space names and preserved-component metadata; no repacking |
| `codec-call` | call `input.method` (`generate`, `encode`, `verify`, `budget`) directly; used to audit decode-only build refusals; `generate` takes `feature` and optional `params` |
| `table-identity` | supply a stock table with `input.identity` overrides; verify wrong-model/release/digest refusal codes |
| `duplicate-stock-table` | load `input.table` twice under a temporary table root; duplicate whole-file MD5 identities must refuse |

`validate-table` mutations may use `delete: true` instead of `value` to remove a
required field. IC-9700 cases deliberately have no output firmware hashes: the
inverse encoder and embedded component seals are unproven. The stock identity,
bootstrap and decoded main SHA-256 were computed from the private E1.50 file;
missing firmware still yields SKIP. Algorithm, full schema and private stock
tests also run with `python3 tools/fwmod/test_ic9700.py`.

LZSS input descriptors: `hex` with `hex`; `zeros` with `length`; `counter` with `length`
uses xorshift32 starting `0x12345678` (xor left 13, right 17, left 5; mask every left
shift to u32, emit low byte). `max-distance` is the first 4095 counter bytes plus its
first 18 bytes again. `golden` is §11 G1. Empty and one-byte cases are explicit. The
initial-ring decode case tests an 18-byte reference independently of the compressor.

Synthetic fixture v1: 224 bytes, initially 192 zeros followed by MD5(zeros×128) and
MD5(zeros×64). Domain `main` is `[0,128)` with digest at 192; `display` is `[128,192)`
with digest at 208. Spaces: `cpu` = bytes `[0,64)` at `0x1000`, growable to `0x1100`;
`assets` = `[64,128)` at zero; `display` = `[128,192)` at `0x2000`. All are writable,
little-endian. Region `zero` is CPU `[0x1010,0x1040)`; `grow` is free RAM
`[0x1040,0x1100)`. Encoding refuses a CPU image larger than its 64-byte slot. Encode
copies each planned space in order, then recomputes both seals. The only budget is
`cpu_slot` (capacity 64). Identity is `TEST`, `1.0`, and the stock MD5 in the cases.
The code asset class has placements in both main and display domains, exercising
multi-domain asset declarations. The fixture codec is registered only inside this adapter, never in production.

Independent expected synthetic output hashes are constructed directly from the specified
writes and MD5 domains (not by calling the engine). Existing G1–G7 remain unchanged.
A new radio adds cases here by exact identity, including one output hash per supported
feature, several sealed domains where applicable, missing-table and factory-asset refusals,
budget failure, stock revert, protected-byte preservation and emulator evidence. Do not
commit stock, decoded images or screenshots. Hashes, lengths and offsets are sufficient.

All 24 IC-705 releases are registered. Pass a directory containing all models (or just
one); missing MD5s still SKIP. The existing 7300/9700 cases and G1–G7 are unchanged.
The `ic705-*` actions live in `radios/ic705/conformance.py`:

- `ic705-feedback`: wholly synthetic forward/reverse feedback and aux continuity.
- `ic705-inverses`: exact original feedback inverse in all four domains, plus
  independent §7/MIT LZSS output and consumed-length comparisons for five streams.
- `ic705-domains`: seal/re-decode, all MD5s, protected clear ranges and preserved
  trailing stored bytes; result contains hashes, lengths and offsets only.
- `ic705-wrong-table`: supply the other radio's actual table, replacing only its
  MD5 to reach codec recognition; incompatible container layouts refuse `E_CODEC`.
  Normal exact-table MD5 checks still run first. Wrong-model/release recipes also
  exercise `E_WRONG_RADIO` / `E_WRONG_RELEASE` through the ordinary build action.
- `ic705-malformed`: bounded size, bootstrap, embedded sub CPU and release/E-J
  cross-check refusals. Transform mutations are re-encoded and re-sealed so these
  test structure rather than merely detecting a damaged seal.
- `ic705-overflow`: RAM extension or an incompressible synthetic body exceeds a
  codec budget; both must refuse `E_BUDGET`.
- `ic705-tamper`: validly sealed protected-graphics/header mutations must refuse
  verification with `E_INTERNAL`.
- `ic705-inspect`: execute CLI inspection and check the actual release identity.
- `ic705-unknown`: change an unsealed header field without changing the container
  layout; an unlisted whole-file MD5 must be `E_UNKNOWN_FIRMWARE`.
- `ic705-no-ram-growth`: without a release-specific region, both the writable-space
  extent and direct encoding must prohibit extending the main body.

Emulator evidence is separate from the portable byte cases. Run
`PYTHONPATH=tools python3 -m fwmod.radios.ic705.emulator --stock STOCK --dat REPACK
--out /tmp/705-fwmod-check`, or `fwmod verify REPACK --stock STOCK --out /tmp/check`.
Build pinned QEMU first. The FIFO harness compares stock and repack with the existing
705 main-screen regression and sweeps candidate RAM through startup/menu activity.
It accepts only the exact recipe-free stock repack and refuses feature/TX builds.
Images, flash files and logs stay outside git; only the metadata report is portable.
For all releases use `python3 -m fwmod.radios.ic705.matrix` through the build host;
its module help gives the complete command. It uses each release's chip-version
arguments, compares each repack to its own stock screen and sweeps RAM separately.
All 24 boot and sweep checks and the boot regressions passed in pre-review 301
(25 Nov 2026). Only E140's marker evidence is declared as a RAM region.
