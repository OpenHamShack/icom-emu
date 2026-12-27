# fwmod: radio-neutral firmware recipes, codecs and release tables

This is the normative contract for **fwmod**, the radio-neutral engine behind the
firmware customisation wizard being ported to Rust in a downstream desktop application
(Windows, macOS and Linux). The reference is [`tools/fwmod/`](../tools/fwmod/).
Only the IC-7300 codec is implemented here. IC-9700, IC-705 and IC-7610 are separate
future additions; §15 is the complete integration contract.

The core owns identity matching, recipe validation, four atomic operations, budgets,
manifest/diff and revert. A codec owns container decoding/encoding and sealing; a
release table owns feature facts and asset placement. A feature missing its table
is unavailable, so a wizard must grey it out. Addresses and slot capacities in the
IC-7300 examples below belong to that radio, never to the core.

The aim is that a port which follows this document reproduces the reference output **byte for
byte**. The [golden vectors](#11-golden-vectors) are how a port checks it does.

Normative words: **must**, **must not** and **refuse** are requirements. "Refuse" means the
build stops, says why, and writes nothing. Everything marked *informative* explains a decision
and can be skipped by a porter.

Contents:

1. [Ground rules](#1-ground-rules)
2. [The container](#2-the-container)
3. [Firmware identity and profiles](#3-firmware-identity-and-profiles)
4. [Recipe files](#4-recipe-files)
5. [Operations](#5-operations)
6. [The build](#6-the-build)
7. [LZSS](#7-lzss)
8. [Budget](#8-budget)
9. [Manifest and diff](#9-manifest-and-diff)
10. [The recipes and their generators](#10-the-recipes-and-their-generators)
11. [Golden vectors](#11-golden-vectors)
12. [Releases supported](#12-releases-supported)
13. [Notes for the Rust port](#13-notes-for-the-rust-port)
14. [The Python tool](#14-the-python-tool)
15. [Adding a radio](#15-adding-a-radio)
16. [Stable refusal codes and conformance](#16-stable-refusal-codes-and-conformance)

## 1. Ground rules

These come from Brian's brief and from the downstream project, where the wizard will run.

**No Icom firmware is shipped, fetched or sent anywhere.**
- The engine only ever reads a stock update file the user supplies (`7300_142.dat`, from
  Icom's site, on the user's own media).
- A front end must not download firmware, bundle it, or upload it.
- Output files stay on the user's machine. In this repository they go only under `private/`
  or `scratch/`; the CLI refuses any other path inside the repository.

**Recipes carry patch bytes only.**
- A recipe holds the small bytes it writes and the original bytes it expects to overwrite at
  those places. A `replace_bytes` operation may quote at most **256** original bytes, and the
  format refuses more.
- Larger originals (a logo mask the recipe zeroes, for example) are named by their MD5, never
  included.
- Whole chunks, fonts or images from Icom never appear in a recipe.

**Fail closed.**
- Every write states what it expects to find first. A recipe made for one release cannot
  apply to another: the first mismatch refuses the build, and nothing is written.
- An unknown key anywhere in a recipe is refused, not ignored. A newer writer may have meant
  something by it.

**Transmit outside the amateur bands is gated.**
- The general-coverage TX recipe is `"restricted": true` and `"default": "off"`, and carries
  its warning text (§10.2).
- A front end must keep every restricted recipe off by default, show its warning, and enable
  it only behind its own operator gate. Desk uses its Restrictions PIN.
- The engine refuses a restricted recipe unless the caller says the gate was passed
  (`allow_restricted`).
- Choosing a market version's band plan (§10.1) is ordinary, but its recipe also carries a
  warning that transmitting outside your licence is illegal and is the operator's
  responsibility. Every recipe's `warnings` must be shown before building.
- **Receive needs no patch.** Every version of the IC-7300 already receives 0.03–74.8 MHz, so
  there is no "widen RX" recipe, and nobody should build one.

**All Rust, no C, no GPL.**
- Every algorithm the port needs is in this document and in MIT-licensed code in this
  repository: the LZSS codec (`tools/icom_fw/lzss.py`, our own), MD5 (RFC 1321, plain, no
  key), and the generators in `tools/fwmod/`.
- Nothing the port needs comes from QEMU, from `qemu/patches/`, or from any other GPL code.
  The emulator is used only to *test* the Python reference; the port does not need it and
  must not link or translate any of it.
- The facts used (addresses, diode tables, band plans) come from this repository's notes,
  which were made by reading the user's own firmware and Icom's service manual.

## 2. The container

The codec interface is defined in §15; it permits any number of named address spaces
and separately sealed domains, with codec-specific transforms before or after LZSS.
The following subsection is the **IC-7300 codec**, not a common container format.

These are the facts about the update file (`7300_1xx.dat`) that the engine relies on. All
integers are little-endian. The full derivation is in
[`notes/container-format.md`](../notes/container-format.md) and
[`notes/firmware-update.md`](../notes/firmware-update.md).

| Container offset | Size | What |
|---|---|---|
| `0x0000` | 16 | version string (not used for identity: it stops changing after 1.14) |
| `0x0010` | 7 × u32 | `size1`…`size7`. `size1` is the length of the flashed blob, `2,436,080` (`0x252bf0`) in every release |
| `0x002c` | `0x10000` | the base loader: flash `0x0`–`0xffff`, one copy on the radio. **Never written** |
| `0x1002c` | u32 | `body_length`: the decompressed main body's length |
| `0x10030` | up to `0x1ffffc` | the main body, LZSS-compressed (§7), then zeros to `0x21002c` |
| `0x21002c` | u32 + data | font1 (fixed 192 KiB slot) |
| `0x24002c` | u32 + data | font2 (fixed 64 KiB slot) |
| `0x25002c` | u32 + data | chunk3: the splash's three alpha masks |
| `0x2c + size1` | 16 | **the update MD5**: MD5 of container bytes `[0x2c, 0x2c + size1)` |
| `0x3c + size1` | to EOF | the DSP and FPGA components, each with its own MD5. **Never written** |

Two address spaces are writable:

- **`body`**: the decompressed main body, addressed as the CPU sees it. The base loader copies
  it to RAM at **`0x20005000`**, so body byte `i` is at address `0x20005000 + i`.
- **`flash`**: the raw bytes of the flashed blob from font1's slot onwards, addressed as a
  slot-A flash offset. Flash offset `f` is container offset `f + 0x2c`. Only
  **`[0x210000, size1)`** may be written: fonts, chunk3, and their slack.

The splash code reads chunk3 through the XIP window at `0x18000000`, so XIP address
`0x18000000 + f` is flash offset `f`. When slot B is running, it adds `0x3f0000` to that
pointer itself. One pointer therefore serves both slots, and recipes always use slot-A
addresses.

## 3. Firmware identity and profiles

### Identity

A firmware's identity is the triple:

- `model`: the codec's exact radio name (e.g. `"IC-7300"`)
- `version`: the digits after the body's literal `"IC-7300 Ver\0"` (regex
  `IC-7300 Ver\x00(\d+\.\d+)`)
- `container_md5`: the MD5 of the **whole stock file**, as 32 lowercase hex digits

Recipes name the identities they apply to. The MD5 locates the stock table; all three fields must then match (§6).

### Profiles

A release table (`tools/fwmod/radios/<radio>/<release>.json`) belongs to one identity.
Along with optional features and asset placement (§15), it declares the only places
where a recipe may put new bytes. The following is a **partial** 1.42 table showing
its identity/free-space fields; §15 lists all required top-level fields:

```json
{
  "fwmod_table": 1,
  "codec": "ic7300-lzss-v1",
  "firmware": {"model": "IC-7300", "version": "1.42",
               "container_md5": "ea3684aab258ad2fe72318f71e0a1977"},
  "facts": {"body_length": 3738392, "stock_body_end": "0x20395b18", "stack_top": "0x205dcf60",
            "catalog": "0x2018ed48", "screen_descriptors": "0x2018fe24"},
  "regions": [
    {"id": "registry-gap", "space": "body", "kind": "padding",
     "start": "0x20199758", "end": "0x201998cc", "evidence": "..."},
    ...
  ]
}
```

A region is `[start, end)` in one space. There are two kinds:

- **`padding`**: inside the stock image. Every byte of the region must be zero in the stock
  file, and the engine checks this on every build.
- **`free-ram`**: beyond the stock image in a growable space, below its codec limit.
  The IC-7300 uses `body` beyond `0x20005000 + body_length` and below `0x20800000`.
  Writing there extends that space with zeros (§5.3).

1.42's regions:

| id | space | range | size | evidence |
|---|---|---|---|---|
| `registry-gap` | body | `0x20199758`–`0x201998cc` | 372 | Zero run after the settings registry's `0x4a` entries, cut at the first address any word in the image points at (`sdk/tools/find_menu_tables.py`). Categories ≥ `0x4a` are never used. The SDK loader's Homebrew Apps row has lived here since 2026-09-25. |
| `font2-slack` | flash | `0x246428`–`0x250000` | 39,896 | Zeros after font2's 25,636 bytes, up to chunk3's slot. Flashed and covered by the update MD5, never read: fonts are opened by their size prefix, `0x20062cec`. Used by the logo patch, whose SD update was rehearsed end to end. |
| `fwmod-ram` | body | `0x205f0000`–`0x20600000` | 65,536 | Above the firmware's RAM: the reset handler sets every mode stack downward from `0x205dcf60` (literal `0x200050c0`), and start-up zero-fills up to it. No literal in the superset disassembly loads an address in `0x205dd000`–`0x2080afff` (`notes/memory-map.md`). It is below the loader's block. **Dynamic**: a RAM marker sweep over `0x205dc000`–`0x20600000` through boot and the full scenario (a build host run `1123-181533-b67697`: boot, scope, modes and bands, MENU, CW keyer, RTTY decode, TX and tune, QSO record and play, expanded scope, voice TX record) found writes only in the stacks below `0x205dcf60`, the positive control, and none in this region. The last step, SD save and load, lost CI-V, which is the emulator's known SD-model gap, so it is not covered. |
| `homebrew-loader` | body | `0x20600000`–`0x20610000` | 65,536 | `sdk/include/hb/abi.h`'s loader block. Never written by the firmware (`ram_marker_sweep.py`, `notes/memory-map.md`). The loader's bss is emitted into the image. |

*Informative — what was rejected.* A zero run that nothing points at is **not** proof of
free space:

- In 1.42 the largest such run, `0x20360b84`–`0x20361040`, is part of the C runtime's RW-data
  load image. The scatter-load table at `0x20360aac` copies `0x20360b54`–`0x2036166c` to
  `0x20390000` at start-up, so bytes written there become the initial values of live
  variables.
- Others are unused slots of fixed-width string tables (FRONT CHECK MODE's 32-byte lines),
  or transparent pixels in icons.

So the one in-image body region is the traced and live-tested registry gap, and new text goes
to RAM above the firmware's.

Release tables hold metadata, addresses, lengths, derived instruction signatures and MD5s,
never an original asset or a decompressed firmware slice. The old `profiles/7300-*.json`
paths are compatibility symlinks to `radios/ic7300/*.json`; there is one source of facts.
The schema and feature fields are in §15.

Profiles hold addresses and MD5s only for original asset evidence. The engine re-checks each region against the stock
file on every build: zero for `padding`, beyond the image for `free-ram`. A wrong profile
therefore refuses instead of overwriting live data.

## 4. Recipe files

**Format: JSON (RFC 8259), UTF-8, ASCII content.**

*Informative — why JSON.* A no_std Rust parser for it is small and common (serde-json-core,
or a few hundred lines by hand), and needs no allocation beyond the recipe's strings. TOML,
the alternative, has a much larger grammar: dates, four string syntaxes, dotted keys and
table arrays. The engine's own data (recipes, profiles, manifests) is therefore all JSON.

The Python front end also accepts a TOML labels file as *input to a generator*, for
convenience. That file is not a recipe, and the port need not read TOML.

Conventions:

- **Integers** that are addresses or words are **strings**: `"0x"` followed by lowercase hex
  (regex `^0x[0-9a-f]+$`). A port therefore never meets a JSON number above 2^31.
- **Counts** (`len`, `fill`, `expect_fill`) are plain JSON numbers.
- **Byte strings** are lowercase hex with an even number of digits (regex
  `^([0-9a-f]{2})*$`). Uppercase is refused.
- The generators write recipes with sorted keys, a two-space indent, a trailing LF and ASCII
  only (Python `json.dumps(j, indent=2, sort_keys=True, ensure_ascii=True) + "\n"`). Readers
  must accept any valid JSON. The fixed layout only matters because the manifest records each
  recipe file's MD5 (§9).

### Top level

| key | type | required | meaning |
|---|---|---|---|
| `fwmod` | number | yes | format version, **1** |
| `id` | string | yes | `^[a-z0-9][a-z0-9.-]*$`, e.g. `region-eur` |
| `title` | string | yes | short name for the wizard |
| `summary` | string | yes | one paragraph: what it does |
| `restricted` | bool | yes | needs the operator gate (§1) |
| `default` | `"on"`/`"off"` | yes | whether a front end pre-selects it. A restricted recipe must be `"off"` |
| `warnings` | [string] | yes | text the front end must show before building. Must be non-empty when restricted |
| `group` | string | no | at most one recipe per group in a build (`region`, `logo`, `labels`, `loader`) |
| `firmware` | [identity] | yes | the identities it applies to (§3) |
| `generator` | object | no | `{name, version, params}`: how it was made. Recorded in the manifest, not interpreted |
| `ops` | [op] | yes | non-empty, applied in order |

Any other top-level key is refused. Every op may carry `"note"` (free text, ignored). Any other
key an op does not define is refused.

## 5. Operations

Common rules:

- `addr`, `at` and `start` are in the op's space.
- A **write** records its range. A write that overlaps any range written earlier in the same
  build, by this recipe or any other, is refused. So every byte is written at most once per
  build.
- **Bounds:** the codec declares each space's base, writable start, current size and limit
  (§15). Any non-empty registered space name is valid. For the IC-7300, `body` is `[0x20005000, 0x20005000 + current body length)`. `flash` is
  `[0x210000, size1)`. Anything outside is refused, except that `write_into_padding` may
  extend the body into a `free-ram` region (§5.3).
- Checks are made against the **current** image, after the earlier ops and recipes.

### 5.1 `replace_bytes`

```json
{"op": "replace_bytes", "space": "body", "addr": "0x2003bd60",
 "expect": "0000a0e3", "new": "0300a0e3"}
```

`space` names a decoded writable address space (`body` or `flash` for the IC-7300). `expect` and `new` must be the same length, from 1 to 256
bytes. Refuse unless the current bytes at `[addr, addr+n)` equal `expect`; then write `new`.

### 5.2 `replace_chunk_region`

```json
{"op": "replace_chunk_region", "space": "flash", "addr": "0x250004", "len": 1188,
 "expect_md5": "…", "fill": 0}
```

For a range whose original is too large, or too much Icom's, to quote:

- `len` is 1 to 1,048,576.
- Exactly one of `expect_md5` (MD5 of the current `len` bytes) or `expect_fill` (every byte
  equals this value, 0–255).
- Exactly one of `new` (hex, exactly `len` bytes) or `fill` (0–255).

Refuse unless the expectation holds; then write.

### 5.3 `write_into_padding`

```json
{"op": "write_into_padding", "region": "fwmod-ram", "at": "0x205f0000",
 "bytes": "466f726d6174204361726400"}
```

New bytes into a declared region of this firmware's profile (§3). In order:

1. Refuse if the profile has no region with this id.
2. Refuse unless `[at, at+n)` lies within `[start, end)`.
3. If the region is `free-ram` and `at + n` is beyond the body's current end, append zero
   bytes to the body until it ends exactly at `at + n`.
4. Refuse unless every current byte in `[at, at+n)` is zero ("already used").
5. Write.

Placement is always explicit (`at`). The generators compute it (§10); the engine allocates
nothing. Two recipes that pick the same bytes are refused, by the zero check or the overlap
rule.

*Informative.* The extension rule is sound because the body's tail RAM, from the stock end
`0x20395b18` to `0x205dcf60`, is zero-filled by the firmware's start-up anyway, and the bytes
above it are the free regions.

### 5.4 `set_pointer`

```json
{"op": "set_pointer", "addr": "0x2018ef0c", "expect": "0x20359a60", "value": "0x205f0000"}
```

`space` defaults to `body` for existing recipes, or explicitly names any decoded
space. `addr` must be a multiple of four; `expect` and `value` must fit u32. Refuse
unless the u32 at `addr` equals `expect`, then write `value` in the space's declared
byte order. The IC-7300 is little-endian.

## 6. The build

Inputs: the stock file's bytes, an ordered list of recipes, and the `allow_restricted` flag.
The radio-neutral steps are: find an exact MD5 table; select its codec; validate all
stock seals and header/layout identity; decode named spaces; validate the table and
its evidence/regions; apply recipes atomically; ask the codec to encode/re-seal;
decode/verify the result against the complete plan; produce manifest/diff. No output
file may be created before all steps succeed. `stock_copy()` validates then returns
the original bytes untouched.

For the **IC-7300 codec**, these steps expand to:

1. **Identify** the stock file (§3). Find the profile whose `container_md5` matches, or refuse
   (`E_UNKNOWN_FIRMWARE`).
2. **Check every stock seal**, including all three preserved DSP/FPGA seals. The main MD5 of `[0x2c, 0x2c+size1)` must equal the 16 bytes at
   `0x2c + size1`.
3. **Unpack:** `body` is the LZSS decompression (§7) of `body_length` bytes from offset
   `0x10030`. `flash` is a copy of container `[0x2c, 0x2c+size1)`.
4. **Check every region** in the profile, as described in §3.
5. **For each recipe, in order:**
   1. Validate it (§4, §5).
   2. Require an exact match of **all three** identity fields. A different model gives
      `E_WRONG_RADIO`; a different release or digest gives `E_WRONG_RELEASE`.
   3. Refuse if it is `restricted` and `allow_restricted` is false.
   4. Refuse if its `group` is already taken by an earlier recipe.
   5. Apply its ops in order. A refusal in any op restores the image to the state before this
      recipe: all or nothing.
6. **Seal**, producing the output (container offsets throughout):
   1. Start from a copy of the stock file.
   2. Write `len(body)` as u32 at `0x1002c`.
   3. Compress the body (§7). Refuse if the compressed length exceeds `0x1ffffc`
      (= `0x21002c − 0x10030`).
   4. Write the compressed body at `0x10030`, then zeros up to `0x21002c`.
   5. For each written `flash` range `[a, b)`, copy `flash[a:b]` to container offset `a + 0x2c`.
   6. Compute MD5 over the container's `[0x2c, 0x2c+size1)` **after** steps ii–v (the length
      word, the body slot and the flash edits are all inside it). Write the 16-byte digest at
      `0x2c + size1`.
   7. Everything else stays the stock bytes: the header, the base loader, and the DSP/FPGA
      components with their own MD5s.
7. **Read back** (required):
   - Parse the output again. Its body must decompress to exactly the planned body.
   - Its flash region must equal the plan.
   - The seal must verify.
   - Every byte outside the body slot, the length word, the flash range and the seal must
     equal the stock file's.
   - The output must be the same length as the stock file.

For independently generated recipes that write disjoint ranges, swapping application
order must preserve output bytes and budgets. This includes disjoint writes sharing a
sealed domain. Recipe entries in the manifest retain caller order; change entries are
sorted. This guarantee does not apply to overlapping writes, conflicting groups or
allocations that choose the same padding. The conformance suite tests both successful
reordering and refusal/rollback.

Order matters in two places only: the recipe order (it fixes which recipe "owns" a byte, and
so which one an overlap error names), and the MD5 being computed last. The Python CLI applies
generated recipes in the order region, gc-tx, labels, logo, loader, then user recipe files as
given. The golden builds use the order listed in §11.

**Revert.** "Stock" is the user's own stock file, checked (steps 1–4) and returned
**untouched**. It is not re-sealed: Icom's own bytes are the safest thing to put back, and the
radio's updater already accepts them. Re-sealing an unmodified body would also give a
different file, because our compressor is not Icom's.

## 7. LZSS

This is the Okumura-style LZSS of `tools/icom_fw/lzss.py` (MIT, ours), which the base loader
decodes.

### Decompress

Inputs: `data`, `start`, `out_len`. Keep a 4096-byte ring buffer `ring`, all zero, and a
cursor `r = 0xfee`. Keep `flags = 0`, then loop while fewer than `out_len` bytes are out:

```
flags >>= 1
if (flags & 0x100) == 0:  flags = next_byte() | 0xff00
if flags & 1:  emit(next_byte())                         # literal
else:                                                    # match
    b1 = next_byte(); b2 = next_byte()
    off = (b1 | ((b2 & 0xf0) << 4)) & 0xfff              # absolute ring index
    n   = (b2 & 0x0f) + 3                                # 3..18
    for k in 0..n-1:
        if out_len reached: stop
        emit(ring[(off + k) & 0xfff])
emit(c): output c; ring[r] = c; r = (r + 1) & 0xfff
```

`next_byte` past the end of `data` is an error. The decoder reads each ring byte *after* the
earlier bytes of the same match have been emitted. That is what makes overlapping (RLE-like)
matches work.

### Compress (normative: the port must produce the same bytes)

The decoder accepts any valid stream. The golden vectors pin *this* encoder's output, so the
port must implement exactly this:

```
n = len(data); out = []; i = 0
chains = {}                 # 3-byte key -> list of positions, oldest first, at most 128
group_bits = []; group_tokens = []

find(i):
    if i + 3 > n: return (0, -1)
    best_len = 0; best = -1; max_len = min(18, n - i)
    for p in reversed(chains.get(data[i:i+3], [])):     # most recent first
        if i - p > 4095: continue
        L = 3
        while L < max_len and data[p+L] == data[i+L]: L += 1
        if L > best_len:                                # strictly longer only
            best_len = L; best = p
            if best_len >= 18: break
    return (best_len, best)

insert(s, count):                                       # after the token is chosen
    for j in s .. s+count-1:
        if j + 3 > n: break
        chains[data[j:j+3]].append(j); drop the oldest if the list exceeds 128

loop while i < n:
    (L, p) = find(i)
    if L >= 3:  token = match(ring_off = (0xfee + p) & 0xfff, L); insert(i, L); i += L
    else:       token = literal(data[i]);                       insert(i, 1); i += 1

literal(c): bit 1, bytes [c]
match(o, L): bit 0, bytes [o & 0xff, ((o >> 4) & 0xf0) | (L - 3)]
Every 8 tokens, and once at the end if any remain: emit the control byte (token k's bit
at bit k, LSB first), then the tokens' bytes in order.
```

Points a port gets wrong:
- The chain is searched **most recent first**, and only a **strictly** longer match replaces
  the best. Ties keep the more recent position.
- Positions are inserted **after** the token at `i` is chosen. `i` is never its own candidate.
- `data[p+L]` may read into the bytes being encoded, past `i`: overlapping matches are allowed
  and correct.
- The final partial group's control byte has zero bits above its token count.
- The reference uses Python byte-string keys. Any map from the 3-byte value to a list of at
  most 128 positions, in insertion order, is equivalent.

**Round trip.** `decompress(compress(x)) == x` holds for every input. The 1.42 body (3,738,392
bytes) compresses to 1,464,385 bytes, where Icom's own compressor gave 1,676,645. Test G4
pins it.

### MD5

MD5 is plain RFC 1321. It is used for the update seal (§6, step 6.vi), for identity, for
`expect_md5`, and for manifest hashes.

## 8. Budget

These are computed on every build and reported in the manifest. A build that does not fit
is refused.

| Budget | Rule | Full build: G7's region-usa + gc-tx + labels + logo, plus the ABI v6 loader |
|---|---|---|
| body slot | compressed body ≤ `0x1ffffc` (2,097,148) | 1,772,235 used, 324,913 free |
| flash slot | the blob after the base loader, `size1 − 0x10000` = 2,370,544, against the slot's `0x3f0000` (4,128,768). Fixed by `size1`: no recipe changes it | 1,758,224 headroom, unused by design |
| body RAM | `0x20005000 + len(body)` ≤ `0x20800000` | ends `0x20604fcc` |
| each region | the bytes written ≤ its size (enforced per op) | registry-gap 352/372, font2-slack 10,384/39,896, fwmod-ram 12/65,536, homebrew-loader 22,908/65,536 |
| loader RAM | the loader image (code, data and bss) ≤ its 64 KiB block | 22,908 bytes (ABI v6) |

*Informative.* Extending the body into free RAM costs compressed space. The zeros from
`0x20395b18` to `0x205f0000` take about 300 KB compressed, which is why a labels-only build's
body is larger than stock's.

## 9. Manifest and diff

The manifest is JSON, written beside the output (`out.json`). It contains no timestamps, so
it is deterministic:

```json
{
  "fwmod": 1,
  "stock":  {"model", "version", "container_md5", "size"},
  "output": {"container_md5", "size", "body_md5", "body_length", "update_md5"},
  "recipes": [{"id", "title", "file_md5", "restricted", "warnings", "generator"}],
  "changes": [{"space", "start", "end", "bytes", "recipe", "op", "kind", "old_md5", "new_md5"}],
  "budget":  {"body_slot", "flash_slot", "body_ram", "regions": {id: {..., "used", "evidence"}}}
}
```

- `changes` is sorted by `(space, start)`.
- `file_md5` is the MD5 of the recipe file's bytes as read.

The **diff** (`out.diff`, informative) is for a person reviewing the build. It has one block
per changed range, showing the old and new bytes when the range is 64 bytes or shorter, and
MD5s otherwise, plus the body length change. It quotes the user's own firmware, so it stays
on their machine with the `.dat`.

## 10. The recipes and their generators

A generator is a small, pure, deterministic function from the stock file and the user's
choices to a recipe. The Rust port may ship the fixed recipes (`tools/fwmod/recipes/1.42/`)
and needs to reimplement only the parameterised generators: logo, labels, and the region
choice if it does not ship all eight files. Each generator's output is pinned by G6.

### 10.1 Band plan (`region-<x>`), all releases

The firmware takes its band plan from a 3 × 8 configuration diode matrix that it scans at
boot ([`notes/diode-matrix.md`](../notes/diode-matrix.md),
[`notes/band-plans.md`](../notes/band-plans.md)). The recipe replaces the scan with a
constant: the diodes that market version has fitted.

**Diode bits.** Diode `D(401 + 3k + r)` is bit `8r + k`. Every version fits
`EVERY = D401|D403|D405|D408|D411|D414|D416|D419|D422 = 0x11ee1` (the service manual's untagged
parts-list lines).

| region | version | extra diodes | word | region code | TX plan |
|---|---|---|---|---|---|
| `usa` | #02 | — | `0x011ee1` | 0 | 160–6 m, 60 m channels, no 4 m |
| `jap` | #01 | D420 D423 | `0x01dee1` | 0 | as USA, plus 4630 kHz emergency mode |
| `eur` | #03 | D410 D417 | `0x013ee9` | 2 | 6 m 50–52, 4 m 70.0–70.5 |
| `itr` | #05 | D407 D417 | `0x013ee5` | 3 | as EUR, 160 m from 1.830 |
| `esp` | #06 | D407 D413 D417 | `0x013ef5` | 4 | as EUR, 160 m 1.810–1.850, 4 m 70.150–70.250 |
| `tpe` | #07 | D407 D410 | `0x011eed` | 5 | channelised 80/6 m, no 4 m |
| `kor` | #08 | D407 D410 D413 | `0x011efd` | 6 | narrow 160/80 m, no 4 m |
| `exp` | #12 | D404 D413 | `0x011ef3` | 7 | as USA, 160 m from 1.810 |

**Finding the scan.** Treat the body as 32-bit words at 4-byte alignment. Find the one place
matching, word by word (value and mask):

```
E92D4FF8/FFFFFFFF  push {r3-fp, lr}
E3A00000/FFFFFFFF  mov r0, #0
E58D0000/FFFFFFFF  str r0, [sp]
E3A04001/FFFFFFFF  mov r4, #1
E59F7000/FFFFF000  ldr r7, [pc, #x]
E1D7A1B4/FFFFFFFF  ldrh sl, [r7, #20]
```

Exactly one match is required. Call its address `fn`. Within the next 64 words, find exactly
one match of:

```
E1C7A1B4/FFFFFFFF  strh sl, [r7, #20]
E59F1000/FFFFF000  ldr r1, [pc, #y]
E59D0000/FFFFFFFF  ldr r0, [sp]
E5810000/FFFFFFFF  str r0, [r1]
E8BD8FF8/FFFFFFFF  pop {r3-fp, pc}
```

The `ldr r1` is at word address `s`. The result literal is at `L = s + 8 + (word & 0xfff)`.
In 1.42, `fn = 0x2003bb88` and `L = 0x2003c7f8`, which holds `0x20390214`.

**The recipe.** One `replace_bytes` at `fn`, `expect` = the 20 stock bytes there. `new` is
five words, with `d` the region's word and `off = L − (fn + 8)` (it must be below `0x1000`):

```
E59F1000 | off                                   ldr  r1, [pc, #off]
E3000000 | (d & 0xF000) << 4 | (d & 0xFFF)       movw r0, #(d & 0xFFFF)
E3400000 | (d >> 12 & 0xF0000) | (d >> 16 & 0xFFF)   movt r0, #(d >> 16)
E5810000                                         str  r0, [r1]
E12FFF1E                                         bx   lr
```

Metadata: `group: "region"`, `restricted: false`, `default: "off"`, `warnings` = the
`REGION_WARNING` text (`gen_region.py`), and `generator: {name: "region", version: 1,
params: {region}}`.

*Informative.* A constant, rather than masking the real scan, means the radio behaves as that
version does whatever board it runs on. The emulator test checks exactly that: the build on
one board must transmit and receive like stock firmware on a board fitted as the chosen
version.

### 10.2 General-coverage TX (`gc-tx`), all releases, restricted

This is the firmware equivalent of removing D422. Find, as above, the one place matching:

```
E92D4001 push {r0, lr};  E59D0000 ldr r0, [sp];  E7E013D0 ubfx r1, r0, #7, #1;
E7E00350 ubfx r0, r0, #6, #1;  E0810080 add r0, r1, r0, lsl #1
```

The word at offset `+0x2c` must be `E3A00000` (`mov r0, #0`). That is where "D419 and D422
fitted" maps to the region's own table. In 1.42 it is at `0x2003bd60`.

The recipe is one `replace_bytes` there: `0000a0e3` becomes `0300a0e3` (`mov r0, #3`), which
selects the continuous 0.1–74.8 MHz table (`0x201989ec` in 1.42). It composes with a region
recipe, whose words keep both diodes fitted.

Metadata: `restricted: true`, `default: "off"`, and `warnings` = exactly:

> Transmitting outside your licence is illegal and is the operator's responsibility. This lets
> the radio transmit anywhere from 0.1 to 74.8 MHz, including frequencies outside the amateur
> bands. Keep it off unless you hold a licence or authority that covers where you will
> transmit.

### 10.3 Boot logo (`logo-<name>`), IC-7300 1.11–1.42

The pipeline is `docs/PATCH-LOGO-IC7300.md`'s, with an integer image step.

**Mask from an image.** Input: RGBA8 pixels, `W × H`, row-major. Decoding the image file is
the front end's job (any PNG decoder gives the same RGBA8). Parameters: `target_h` (default
44), `max_w` (default 440), `invert` (default false).

1. **Opacity** of each pixel:
   - `Y = (299R + 587G + 114B + 500) // 1000`
   - if `invert`: `Y = 255 − Y`
   - `O = (Y·A + 127) // 255`
2. **Crop** to the bounding box of pixels with `O > 8`. Refuse if there are none. The crop
   is `cw × ch`.
3. **Size:**
   - `dh = target_h`
   - `dw = max(1, (2·cw·dh + ch) // (2·ch))`
   - if `dw > max_w`: `dw = max_w`, then `dh = max(1, (2·ch·dw + cw) // (2·cw))`
4. **Resize** with an exact box filter:
   - On a common integer axis, source pixel `s` covers `[s·dw, (s+1)·dw)` and output pixel
     `d` covers `[d·cw, (d+1)·cw)`.
   - The weight `wx(d, s)` is their overlap length. `wy` is the same in y, with `dh` and `ch`.
   - Output = `(Σ O·wx·wy + (cw·ch)//2) // (cw·ch)`. Every output pixel's weights sum to
     `cw·ch`.
   - Compute exactly, in integers. The reference does a horizontal pass and then a vertical
     pass over unrounded sums, which is the same sum.
5. **Rows** of `dw` bytes, padded with zeros to the stride `(dw + 3) & ~3`.

**Release lookup.** All image headers, instruction sites, pointers, dimensions, stride
and placement rules come from `features.logo`, not from generator constants. The numeric
example below is 1.42. In 1.41 the ring/wordmark headers are `0x203282f8`/`0x20328310`,
and x instructions are `0x2008ffa4`/`0x2008ffe0` (y at +8). The table stores MD5 evidence
for both headers and four position instructions.
For 1.11–1.40, `tools/fwmod/radios/ic7300/discover_ui.py` independently finds the
three dimension/XIP-pointer headers, their pointer array, and the paired ARM position
instructions and calls. The release tables check the two edited headers, four
instructions, pointer array and stock masks. No release's addresses are extrapolated.

**Placement.** Default `pos = (240 − dw//2, 121 − dh//2)`: centred where ICOM was centred.
Refuse unless `0 ≤ x`, `0 ≤ y`, `x + dw ≤ 480` and `y + dh ≤ 165` (the top of "IC-7300").
The data goes at `at = (font2-slack.start + 255) & ~255`. Refuse if it runs past the region's
end.

**Ops, in this order:**

1. `write_into_padding font2-slack at`: the padded rows.
2. `replace_bytes` body `0x20328d50`: `9a0000002c000000` becomes `u32 dw, u32 dh`.
3. `set_pointer 0x20328d5c`: `0x182504a4` becomes `0x18000000 + at − 4`.
4. `replace_bytes 0x20090690` (`mov r0, #163`) and `0x20090698` (`mov r0, #99`) become
   `mov r0, #x` and `mov r0, #y`.
   - ARM immediate encoding: the 8-bit `imm` rotated right by `2·rot`, with the smallest
     `rot` (0–15) that works. The word is `E3A00000 | rot << 8 | imm`. Refuse if none works.
5. **The ring:**
   - If `keep_ring`: `rx = x − 13`, `ry = y − 35`, both of which must be ≥ 0. Write
     `replace_bytes 0x20090654` and `0x2009065c` (stock `mov r0, #150` and `#64`).
   - Otherwise: `replace_chunk_region flash 0x250004 len 1188 expect_md5 <MD5 of the stock
     ring mask> fill 0`.
6. Drop any `replace_bytes` whose `new` equals its `expect`.

Metadata: `group: "logo"`, `params: {width, height, x, y, keep_ring, mask_md5}` (`mask_md5` is
the MD5 of the unpadded rows).

### 10.4 Menu labels (`labels`), 1.11–1.42

**Tables.** All addresses for 1.42. They are found per release by
`sdk/tools/find_menu_tables.py`'s anchors (and `radios/ic7300/discover_ui.py` for the
older layouts) and stored in `features.labels.tables`. Record sizes, counts, English field offsets,
icon handling, encoding and maximum byte lengths are release data. Available stock
files have resolved addresses and table MD5 checks, including 1.40.

| table | base | record | count | English text field |
|---|---|---|---|---|
| `catalog` (SET list rows) | `0x2018ed48` | 20 | 39 | `+0xc` |
| `screen-title` | `0x2018fe24` | 24 | `0x61` (screens `0x13`…) | `+0x8` |
| `screen-label` | same | 24 | `0x61` | `+0xc`. A first byte below `0x20` is an icon and is kept |
| `setting` | `0x20190ecc` | `0x40` | 326 | `+0x28` |

The consecutive "Beep Level" / "Beep Level Limit" records anchor the settings table.
Their indices are 29/30 in 1.11–1.21 and 31/32 in 1.30–1.42. Record-run boundaries
are checked independently, including both language pointers and the neighboring records.

| releases | catalog records | screen records (from SET) | setting records |
|---|---|---|---|
| 1.11–1.14 | 37 | 90 | 258 |
| 1.20–1.21 | 37 | 90 | 261 |
| 1.30 | 37 | 92 | 264 |
| 1.40 | 39 | 97 | 325 |
| 1.41–1.42 | 39 | 97 | 326 |

The SET descriptor anchors the contiguous 24-byte records; subtracting 1.42's
SD CARD screen index would include unrelated records in older releases. The SD CARD
registry/list is found separately: seven rows before 1.20, eight afterwards.
Printable ASCII is the rename input encoding. Some untouched English OEM strings
contain Shift-JIS arrow/delta glyphs; those strings are preserved, not re-encoded.

**Input.** An ordered list of `(from, to)`: the stock English text and the new text.

**For each pair:**

1. **Refuse** if:
   - `from` repeats an earlier pair;
   - either string is not printable ASCII (`0x20`–`0x7e`);
   - no field's text equals `from`;
   - unless `allow_tx_related`: `from` or `to`, uppercased, contains a whole word from:
     TX RF POWER PWR TUNER TUNE VOX SPLIT PTT TIME-OUT TIMER EMERGENCY *n*KHZ ANT ALC DRIVE,
     BAND EDGE, INHIBIT KEY KEYING BK-IN SEND TRANSMIT;
   - `len(to)` exceeds the longest text already held by the table of any matching field
     (1.42: catalog 24, screen 27, setting 38).
2. **For each distinct string address `P`** among the matching fields (ascending), let
   `old = icon + from + NUL` and `new = icon + to`:
   - **In place** if `len(new) < len(old)` and no word of the body (4-byte aligned) points
     strictly inside `(P, P + len(old))`: `replace_bytes P`, `expect old`, new text padded
     with NULs to `len(old)`.
   - **Otherwise relocate.** `at = (cursor + 3) & ~3`, with `cursor` starting at
     `fwmod-ram.start` and moving to `at + len(new) + 1` after each relocation. Emit
     `write_into_padding fwmod-ram at`, with bytes `new + NUL`, then one `set_pointer` per
     matching field at `P` (ascending field address order as listed: catalog, screens, then
     settings), `expect P`, `value at`.

Metadata: `group: "labels"`, `warnings` = `LABEL_WARNING`: a label must not misdescribe what an
item does, especially a transmit- or safety-related one. The `summary` lists each rename, and
for in-place renames how many other references share the string. `params: {renames,
allow_tx_related}`.

### 10.5 Apps (`homebrew-loader`), 1.40–1.42

This recipe is derived from `sdk/loader/build.py`, which needs a C cross-compiler, so a port
does **not** reimplement it. The Python tool generates the recipe, and the wizard ships the
resulting JSON. **icom-emu, including `sdk/loader`, is MIT under `LICENSE`; a port may
carry the loader recipe's data with that MIT copyright/permission notice.** The JSON is regenerated whenever
the loader changes. Generate each release from its own stock identity;
`gen_loader.py` passes that release explicitly to the SDK builder. An ambient
`HB_FW` cannot select a different release for a recipe.

Ship three files per supported release: both entry points (`fwmod recipe loader`), `--no-sd-row`, and
`--no-apps-tile`. Each recipe contains:

- one `replace_bytes` per changed word run in the stock image: the loader's hooks, the
  command `0x37` handler, and, when chosen, the SD CARD registry entry
  (`sd_row`, 8 bytes) and the MENU draw call (`apps_tile`); the addresses
  come from the selected release table (1.42: `0x20199500` / `0x2008068c`).
  The FUNCTION draw, page-command and ten handler wrappers are always included;
- one `write_into_padding registry-gap`: the Homebrew Apps catalog record, the 14 picker
  slots (claimed even though zero, because the loader fills them at run time), the row list
  and the label;
- one `write_into_padding homebrew-loader 0x20600000`: the loader image. Its size is the
  loader RAM budget.

`params: {sd_row, apps_tile, loader_md5}`. A build with neither entry point is refused.

## 11. Golden vectors

A port must reproduce every value here. G1–G3 need no firmware. G4–G7 start from the
user's stock `7300_142.dat` (MD5 `ea3684aab258ad2fe72318f71e0a1977`, the same file for
everyone). `tools/fwmod/vectors.py` prints them, and `tools/fwmod/golden.json` is the
machine-readable copy that `test_fwmod.py` checks.

Inputs:

- **G1:** `bytes((i*7 + (i>>5)) & 0xff for i in 0..19999) + "ABCDEFGH"×300 + 5000 zero
  bytes + bytes(0..255)×4`.
- **G2/G3:** a 64×32 RGBA image. A transparent 4-pixel frame surrounds a ramp
  `v = (8x) & 0xff`, with R = G = B = v and A = 128 where `(x+y) % 5 == 0`, 255 elsewhere.
- **G5:** `machines/ic7300/patches/logo/gm4bri.png` (ours) decoded to RGBA8.
- **G6/G7:** labels `Format → Format Card`, `Unmount → Eject`,
  `Screen Capture View → Screenshot Viewer`; logo = G5 with the default size and placement.
  Builds apply recipes in the order listed.

| vector | value |
|---|---|
| G1 LZSS compress(synthetic) | 28,424 → 4,200 bytes, MD5 `eb21e681b7c9e66b711e70c09f049afd` |
| G2 mask(synthetic, target_h 20) | 47×20, rows MD5 `8d80a110fe699c3907d51d0f68e15c99` |
| G3 mask(synthetic, target_h 100, max_w 120) | 120×51, `e6c0d5f6705e769f239d26ebdda479e0` |
| G4 LZSS compress(1.42 body) | 3,738,392 → 1,464,385, `557d07ca928e4209f4de07c031036a47` |
| G5 mask(gm4bri.png) | 235×44, `e6cc9893bb63f1cbb25d7ad7d371763d` |
| G6 recipe file region-eur | `505d4e1c2af222c9ab664983c0ea47e2` |
| G6 recipe file region-usa | `225d75f61dc311ff71a9d24cee5f4a9d` |
| G6 recipe file gc-tx | `694693af9660390a02ebfe56e3a4bacc` |
| G6 recipe file labels | `c7c15bf37f2b7a26605328ced96c8dd8` |
| G6 recipe file logo (ring kept) | `b2643553c5015e0bfe31bb1b9b49bf28` |
| G6 recipe file logo (ring removed) | `86c2878f89a92a7d0f3cd6c7fca71cc3` |
| G7 build region-eur | `8fb5b71338ffa158acb63415f734f9d7`, body `bf962cc698170efab9ac4aa005fd5a33` |
| G7 build gc-tx | `5e448bb4ba44f4721a8776578d160f17`, body `826e0c67dee969cc969bf3de7408750f` |
| G7 build labels | `2daafb79a782a67ae8c149ead7adfef8`, body `00dd35572e0e48a61c51f79e3f166faf` |
| G7 build logo | `727bb57e9e322f0cfe2ec62fcfc0d457`, body `0c155c76de533cd234387228b0f8a8de` |
| G7 build logo, ring removed | `ec14ea085e0f84534a83e80ee55ae063`, body `7b3d9d0a061e4897a4f81412e807b030` |
| G7 build region-usa + gc-tx + labels + logo | `60d9ea3fc3cafc1593d036d24dd7a333`, body `43a19fade887820257288011f74baa25` |

A recipe file's MD5 (G6) depends on the exact JSON layout in §4. If a port only *reads*
recipes, G6 checks the files it ships, and G7 checks what it builds from them. The loader
build is not a vector: its bytes follow `sdk/loader`. Its manifest's `loader_md5` names the
loader it carries.

## 12. Releases supported

The ten release identities and all prior region/free-space facts are migrated to
`tools/fwmod/radios/ic7300/<release>.json`. Availability is table based; it is distinct
from an emulator proof. Missing stock is never counted as a pass.

The job that wrote these tables had only 1.41 and 1.42. The other eight were checked
afterwards on a host with all ten (24 Nov 2026): `test_fwmod.py` all pass;
`conformance/run.py` 121 pass, 0 skip, 0 fail; and `region` usa/eur/jap plus the
restricted `gc-tx` (byte check only) for 1.11, 1.12, 1.13, 1.14, 1.20, 1.21, 1.30 and
1.40 build byte-identical outputs before and after the table migration (32 builds).
The UI investigation on 25 Nov 2026 had all ten stock files. It added independently
discovered label/logo tables for 1.11–1.40 and replaced 1.40's settings locator with
an address, a corrected count (325) and bounded MD5 checks. The task report and
compatibility MD5 table are in `tasks/emu-emu7300fwmodoldrelea/`.
The final UI suite has 203 conformance passes and 17 unit-test passes, with zero
skips. All 110 compatibility builds match the base in MD5 and length; the matrix
includes all eight region variants on every release, existing label/logo variants,
all three loader entry-point combinations, stock repacks and restricted byte tests.

| release | region / restricted gc-tx | labels | logo | loader / menu hooks |
|---|---|---|---|---|
| 1.11 | available | available | available | no table |
| 1.12 | available | available | available | no table |
| 1.13 | available | available | available | no table |
| 1.14 | available | available | available | no table |
| 1.20 | available | available | available | no table |
| 1.21 | available | available | available | no table |
| 1.30 | available | available | available | no table |
| 1.40 | available | available | available | available |
| 1.41 | available | available | available | available |
| 1.42 | available | available | available | available |
| IC-705 1.40-E | no table (factory destination untraced) | no table | no table | no table |

IC-705 E140 has stock-repack support under `radios/ic705/1.40-E.json`, identified by
whole-file MD5 `2c9c1d7f3fc80ef173e01d841cd1248a`. Its deterministic repack is
12,279,020 bytes, MD5 `8d299c94d4debce2d4c4d2c1dbc5cac5`; recompression need not
match Icom's encoder. Bootstrap/loader, embedded sub CPU, graphics, fonts, and all
three trailing domains stay protected. All seven optional features have explicit
omission reasons, including font replacement. There is no RX recipe: the existing
RX tables already cover 0.03–200 and 400–470 MHz. No 7300 diode strategy is applied
to this radio. The other 705 releases were absent from this contribution's inputs.

No font-swap recipe is currently proved. Its asset is in the IC-7300 container, but
its feature table is absent (`E_NO_TABLE`).
The ABI v6 loader supports 1.40, 1.41 and 1.42, including resident-app FUNCTION
tiles. Address profiles under `sdk/loader/profiles/` record discovery anchors for
all runtime and patch addresses. `sdk/tools/find_loader_hooks.py` re-finds them
from supplied stock firmware, combining the menu anchors with exact unique
normalized A32 windows, literal references and structure-field offsets. No Icom
instruction slices are distributed. The SDK rejects a wrong release by its whole
container/body hashes before compiling. The fwmod loader recipe selects the
profile from the identified stock, and its `sd_row`/`apps_tile` options retain their
existing meaning; FUNCTION hooks remain part of the loader with either option.
The default 1.42 output remains byte-identical to efde0ff (MD5
`eeb1ae470561a73caae08d2dbda00112`). Apps must be built for the same release
(`sdk/tools/build_app.py --fw`); the ABI v6 runtime checks `fw_build`.

General-coverage TX stays restricted/default off and
is built only inside byte-checking tests in this job; no new emulator claim is made.

Loader validation on 25 Nov 2026, in the local Debian build container:

| releases | checks | result |
|---|---|---|
| 1.40, 1.41, 1.42 | all 16 SDK emulator scenarios, including FUNCTION tiles and no-app equivalence | 16/16 on each release, three runs each |
| 1.40, 1.41, 1.42 | SDK profile regeneration and stock rejection; all three fwmod loader entry-point combinations, including a conflicting ambient `HB_FW` | pass |
| all available stock inputs | fwmod unit functions; conformance | all 17 unit functions pass; 282 conformance passes, no skips/failures |
| stock 1.42 | boot regression; loader container versus efde0ff | main-screen hash unchanged; all three loader containers byte-identical, MD5 above |

These SDK runs used isolated build/card directories sharing the pinned QEMU
binary. The build host refused SSH; its requested three-run-per-release matrix remains
unverified. No physical radio was used. Existing MENU tests exercised SCOPE open
and close successfully in all nine clean runs. A diagnostic QMP connection caused
one discarded harness timeout; the sampled `0x200051c4` is the stock IRQ-entry
stub, so that sample alone does not identify an abort or reproduce the earlier
reported stall.

Emulator-verified in the earlier table-migration job (`emu_check.py`, FIFO transport):

| release | feature / variants | result |
|---|---|---|
| 1.41 | logo; labels; region-eur | 3 builds, all checks pass |
| 1.42 | logo; labels; all eight region variants; loader with both entry points, without SD row, without APPS tile; combined region/labels/logo/loader | 14 builds, all checks pass |
| IC-705 1.40-E | stock reference with startup/UI RAM markers; stock repack; codec-encoded full RAM marker | all three boots match the existing 705 main-screen regression; markers survive 40/80 guest seconds; no TX |

Emulator-verified on 25 Nov 2026 (`emu_check.py`, TCP/Unix loopback transport):

| releases | features | result |
|---|---|---|
| 1.11, 1.12, 1.13, 1.14, 1.20, 1.21, 1.30, 1.40 | labels (all four text fields, relocation, in-place text and icon); logo with ring | 16 feature reports, all checks pass |
| 1.42 | labels and logo, shared-harness regression | 2 feature reports, all checks pass |

Per-feature output hashes and check counts are in
`tasks/emu-emu7300fwmodoldrelea/emulator.tsv`. The old-release POWER wait uses
`sleep=on`; mask matching selects the actual splash instead of the bright main
frequency display. The stock 1.11 splash peaks at 202/255: pixel comparison uses
that measured stock intensity, and also requires the live XIP mask to match exactly.
Stock RAM markers cover all 64 KiB of `fwmod-ram` through boot, Function and SD CARD
menus, with a changed startup/stack page as positive control. This is scenario
evidence, not an exhaustive proof for every possible firmware action.

The task report records each passing variant; its compatibility table records output
hashes for all previously supported builds of the supplied releases. Only these passing runs are
called **emulator-verified** here. Restricted general-coverage builds were excluded.
 Historical 1.42 evidence
includes the logo SD-update rehearsal (`docs/PATCH-LOGO-IC7300.md`); it is not a new
run in this job. `fwmod inspect` and `fwmod capabilities --stock FILE` report the
validated per-file capabilities, including missing-table and factory-placement codes.

## 13. Notes for the Rust port

- **Port the core once.** Implement `Codec` and schema-1 release tables (§15), not an
  IC-7300-shaped engine. Sealed domains, spaces and budgets are named dynamically.
- **Run portable cases.** `conformance/cases.json` checks stable codes and synthetic
  multi-domain behavior as well as private stock cases (§16). A missing MD5 is skipped.
- **Capabilities drive the UI.** Query the loaded stock, grey out unavailable features
  with their reason, and give `E_ASSET_NOT_IN_CONTAINER` priority over a missing table.

- **Read the user's file; never embed one.** Test against the golden vectors with the user's
  own stock file present at test time, as `test_fwmod.py` does.
- **LZSS is the hot path.** The reference packs the 1.42 body in about 10 s in Python. A
  port is expected to be much faster, but must make the *same* choices (§7). Hash chains
  capped at 128, most recent first, and strictly-longer replacement are the three easiest to
  get subtly wrong. Verify G1, then G4.
- **Memory.** A build holds the stock file (3.9 MB), the body (3.7 MB, up to 6.3 MB with the
  loader's extension), the compressed body (≤ 2 MB) and the output (3.9 MB). Building the
  output in place over a copy of the stock file is allowed: §6 step 6 only ever overwrites.
- **No floating point anywhere.** The image pipeline is integer by design (§10.3); a
  float-based resize will not match G2, G3 or G5.
- **Integer widths.** Box-filter sums reach `255 · cw · ch`, so use u64 for large source
  images. Addresses are u32.
- **Atomic recipes.** Apply a recipe to a scratch copy (or keep an undo log), so a refusal
  part-way through leaves the image as it was.
- **Overlap and zero checks are both needed.** The zero check catches two recipes choosing the
  same padding. The overlap check catches two `replace_bytes` at one place, and names the
  recipe that got there first.
- **Validate before applying.** Reject unknown keys, uppercase hex, numbers where hex strings
  are required, and over-long `expect` at load time, so a bad recipe fails before the user
  starts.
- **Show every recipe's `warnings`,** and gate `restricted` recipes behind the operator's own
  gate (Desk's Restrictions PIN). Never pre-select a restricted recipe.
- **Labels: icon bytes.** A screen label's first byte may be an icon (below `0x20`). It is
  matched off, kept, and counted in the length.
- **Do not port `build.py`, QEMU, or anything under `qemu/`.** The loader recipe is data the
  Python tool produces (§10.5).

## 14. The Python tool

```
P=emu/.venv/bin/python3          # Pillow, for --logo
$P tools/fwmod/fwmod build --stock private/ic7300/7300_142.dat \
    --logo mylogo.png --region eur --labels tools/fwmod/recipes/labels-example.toml \
    --loader -o private/ic7300/patched/7300_142-mine.dat
$P tools/fwmod/fwmod stock --stock private/ic7300/7300_142.dat -o private/.../7300_142.dat
$P tools/fwmod/fwmod recipe region --stock ... --region usa -o region-usa.json
$P tools/fwmod/fwmod inspect --stock ...
bash -c '"$PY" tools/fwmod/fwmod verify OUT.dat \
    --stock private/ic7300/7300_142.dat [--sd-update]'
```

`build` writes `OUT.dat`, `OUT.json` (the manifest) and `OUT.diff`. `--save-recipes DIR` keeps
the generated recipes.

Tests:
- Unit tests: `tools/fwmod/test_fwmod.py`.
- Every feature in the emulator, plus a combined build and the SD-card update rehearsal:
  `bash -c '"$PY" tools/fwmod/test_emu.py --sd-update'`.

Install a build the way `docs/PATCH-LOGO-IC7300.md` describes, and take the JTAG dump of
[`RECOVERY-IC7300.md`](RECOVERY-IC7300.md) first. **None of this has run on a real radio.**

## 15. Adding a radio

This section is sufficient for a separate IC-9700, IC-705 or IC-7610 session. Do not
change `engine.py`, `codec.py`, `tables.py` or the operation format to add one.
Implement a codec under `radios/<radio>/`, register it in `radios/__init__.py`, and
add schema-1 release tables and conformance cases. A new strategy belongs in that
radio package; it must emit the same four operations. No private decoder source is
copied into git by this job. The IC-705 codec imports the already-vendored SQ6EMM
MIT decoder in `machines/ic705/tools/byof/`, with its original LICENSE. Private
patch JSONs and `icom_patch.py` remain out of scope.

The 705 port needs no new feature strategy or core change. Feedback XOR (key
0x19) surrounds the same §7 LZSS format: zero-filled 4096-byte ring, cursor 0xfee,
LSB-first flags and absolute-ring matches of 3–18 bytes. The conformance adapter
compares both independent decoders' output **and consumed length** for main, aux1,
aux2, DSP and WLAN, and proves the feedback inverse in every domain. Main LZSS
lengths live at clear-domain 0x10000, stream at 0x10008, with capacity ending before
the embedded sub CPU at 0x262000. Encoding pads the stream to four bytes with FF,
retains bytes beyond the new stream, re-encodes the main domain and seals the stored
bytes. Each other domain remains byte-identical. `release()` checks the header
build tag against image +0x50, independently counts release literals, and checks
the E/J code at +0x40 and the distinct fixed comparison code; facts record hashes,
lengths and addresses rather than those original strings. The instruction at
0x2002f318 points via 0x2002f3e8 to the image code; the fixed code is at 0x2002f3d4.

### Codec functions and guarantees

The executable interface is `tools/fwmod/codec.py`. The codec has string attributes
`name` (unique stable codec id) and `model` (exact identity model), and these functions:

| function | input → output | required guarantee |
|---|---|---|
| `probe(stock)` | bytes → bool | bounded, non-mutating header/layout recognition; no filename guesses; ambiguous/absent codec is `E_CODEC` |
| `decode(stock)` | bytes → `Image` | validate structure, sizes, transforms and **every** seal before exposing writable data; malformed input is `E_CODEC`, bad digest `E_MD5_MISMATCH`; bound decompression/allocation |
| `release(stock, image)` | bytes + decoded image → string | derive the release from header and/or an independently located version field; cross-check model/layout; never infer a release from filename |
| `validate_table(profile, image=None)` | table, optional decoded image → unit | validate every strategy field without firmware; with image, validate unique anchors, lengths, bounds and evidence; refuse `E_TABLE` |
| `generate(feature, stock, image, profile, identity, params, stock_path=None)` | loaded stock context and feature parameters → recipe object | use only the matching table; check placement first; emit validated fail-closed operations; no mutation; unsupported generator is `E_NO_TABLE` |
| `encode(stock, image)` | original bytes + complete planned spaces → bytes | apply the documented deterministic transforms, update lengths/checksums/digests, preserve protected bytes, enforce all capacities; `E_BUDGET` on overflow |
| `verify(stock, output, image)` | bytes + plan → unit | independently decode output, verify every seal, compare **all writable ranges** with the plan, verify lengths/protected bytes; fail `E_INTERNAL` if a validly sealed output differs from the plan |
| `budget(stock, output, image)` | bytes + plan → object | named budget objects with integer byte counts `used`, `capacity`, `free`; negative free is never returned from a successful build; optional address-based RAM budget |
| `summary(output, image)` | bytes + plan → object | hash/length/offset metadata only, merged into manifest output; no original data |

The CLI optionally calls `profile(stock)` for radio-specific profile discovery and
`emulator_check(args)` for a verification harness. A codec without either tool gets
`E_NO_TABLE` for that command; it can still build using proved release tables.
The CLI dispatches recipe generation through the codec, so a new radio's generator
implementation and table strategies stay within its own package.

`Image` contains `spaces: {name: Space}`, `domains: [SealDomain]`, and codec-private
`metadata`. Names are non-empty strings. `Space` contains mutable `data`, integer
`base`, `write_start`, exclusive `limit`, string `domain`, bool `grow` (default false),
and `byteorder` (`little` or `big`, default little). Addresses are byte addresses;
`data[i]` is at `base+i`. Existing bytes are writable only from `write_start` to
`min(base+len(data),limit)`. Only `write_into_padding` in a declared `free-ram` region
can extend a growable space, filling the gap with zero. Spaces must not alias writable
physical bytes: expose each physical target once, or refuse aliasing in the codec.
Read-only data stays codec-private or in preserved domains, never in writable spaces.

`SealDomain` contains string `name`, integer container offsets `start`, exclusive
`end`, `digest_offset`, algorithm string (`md5` here), and bool `editable` (default
false). Several spaces can belong to a domain. A container can have **any number of
domains**, including independent main CPU, display/sub CPU and FPGA/DDC domains.
Codecs own order-dependent/nested checksums and noncontiguous sealing if needed;
`metadata` can hold that plan. The core never assumes one update MD5, one RAM base,
one image length or one compression stream. All published writable spaces must name
an editable domain. Codec decode must check bounds, domain overlap and digest sizes.

For the IC-7300, `probe` checks its build-header marker/layout; the 16-byte build-tool
string is **not** its release (it stopped changing after 1.14). `release` reads the
body's version literal; the whole-file MD5 chooses the exact release table. It has
one editable main domain and three preserved DSP/FPGA domains. Encoding retains the
existing §6 byte choices, so G1–G7 and prior recipe outputs stay unchanged.

**Cross-check against the IC-9700 notes.** `notes/ic9700-container-format.md` records
a different header at `0x14`, two varying bundles, six independently versioned units,
and warnings that shifting packed components invalidate fixed-offset diff guesses.
It is an earlier, explicitly uncracked snapshot; the current
`machines/ic9700/tools/build_flash.py` delegates autokey descrambling through
`ICOM_RZA1_DECODE` and then locates/decompresses the main LZSS image. These fit this
interface: header probing/version extraction and descrambling are internal to decode;
the inverse scrambling, component relocation and re-sealing are internal to encode;
multiple units/domains are metadata/domain records. That read-only decoder does
**not** establish a correct inverse encoder. A future 9700/705 codec must prove that
inverse and all seals before enabling builds. No core fixed-slot assumption needs
changing. The IC-7610's unknown byte transforms likewise belong in its future codec;
this contract does not pretend its format has already been implemented.

### Release-table schema 1

File: `tools/fwmod/radios/<radio>/<release>.json`, UTF-8 JSON. The filename is for
people; exact identity is authoritative. Unknown top-level fields, duplicate region
ids, invalid types, missing required fields and duplicate stock MD5 identities must
be refused. Addresses/words are lowercase `0x` hex strings; counts, sizes, offsets
within records, dimensions and alignments are JSON integers in **bytes**, unless
specified otherwise. Booleans are not integers. Original assets are identified only
by MD5, lengths and offsets. Derived opcode/mask signatures are not binary dumps.

| field | type / required | meaning and validation |
|---|---|---|
| `fwmod_table` | integer, required | exactly 1 |
| `firmware` | object, required | exactly non-empty `model`, `version`, lowercase 32-digit `container_md5`; all three must match loaded stock |
| `codec` | string, required | registered codec name; model must agree |
| `facts` | object, required | informative, radio-owned evidence metadata (e.g. body length, stack top, menu addresses, header MD5/length, emulator observation addresses); never overrides codec bounds or feature availability |
| `regions` | array, required (may be empty) | objects with exactly `id`, `space`, `kind`, `start`, `end`, `evidence`; id/space/evidence non-empty strings, kind `padding` or `free-ram`, hex byte addresses, end > start; padding must be zero inside writable stock; free RAM must begin beyond stock and end within a growable space limit |
| `assets` | object, required | all six classes below, even when no feature is supported |
| `features` | object, required (may be empty) | optional feature objects keyed `region`, `gc-tx`, `logo`, `labels`, `loader`, `menu-tiles`, `fonts`; extensions are radio strategy-owned |
| `unavailable` | object, required | non-empty reason string for every standard feature omitted from `features`; the same feature cannot appear in both |

Each asset class is one of `boot_logo`, `menu_tiles`, `fonts`, `label_text`,
`coverage_tables`, `code`. A placement record has `placement` (`container` or
`factory`), non-empty `location` (human-readable physical location) and `evidence`.
Container placement additionally requires `domain`, which must exist in the
codec's domain list. Optional `space`, when exposed, must exist and belong to that
domain. Assets inside a preserved domain may omit `space`. A class may be either
one placement record or a non-empty array of these records, e.g. `code` in both
main CPU and sub/display domains. A factory record must not claim a container
domain/space. If a required asset class includes any factory placement, its feature
is unavailable with the physical location in the reason.

A feature has required `strategy` (validated by its codec), `asset_classes` (non-empty
array of class names), and `evidence` (non-empty string naming the proof). Optional
`regions` lists required declared region ids; optional `checks` contains objects
with exactly `space`, `addr` (hex byte address), `length` (positive byte count), `md5`
(lowercase 32-digit digest). Every check is bounded and recomputed against stock.
Omission is preferable to an unproved pointer. `gc-tx` additionally requires
`restricted: true`, `default: "off"`; no capability query generates or builds it.

`capabilities(stock)` first validates the complete stock/table. For each standard
feature it returns `{status: "available"}` or
`{status: "unavailable", code, reason}`. If an asset dependency is factory-only,
`E_ASSET_NOT_IN_CONTAINER` takes priority, even if the feature table is absent. The
reason must name the asset and its physical location. Otherwise an absent table is
`E_NO_TABLE` with its recorded reason. A malformed table or corrupt stock is an
error, never an available capability. Querying table declarations without stock is
a separate conformance action, not a claim that a supplied file was validated.

### Feature fields and their proof

These are the shipped strategies. New radios may implement another strategy with
its own explicitly specified fields and codec validator, keeping the common shape
and the four operations. All field sets below are closed: unspecified keys refuse.

| strategy | required fields (in addition to common fields) | units and checks |
|---|---|---|
| `a8-arm-splash-v1` (`logo`) | `body_base`, `container_bias`, `space`, `region`, `pixel_format`, `stride_alignment`, `placement_alignment`, `pointer_base`, `pointer_bias`, `screen`, `subtitle_top`, `centre`, `ring_offset`, `headers`, `positions` | hex bases/bias-to-container; space/region names; pixel format exactly `a8`; positive power-of-two byte alignments; pointer bias integer bytes; screen `[width,height]`, centre `[x,y]`, ring offset `[dx,dy]` in integer pixels; subtitle top positive and within screen; two headers (ring then wordmark), each `{addr,width,height,pointer}`, word-aligned hex addr/pointer and positive pixel dimensions; positions exactly hex word-aligned `ring_x`, `ring_y`, `word_x`, `word_y` ARM instruction addresses |
| `pointer-text-v1` (`labels`) | `body_base`, `encoding`, `printable`, `icon_below`, `alignment`, `relocation_region`, `tables` | hex base; encoding `ascii`, printable `[32,126]`; icon threshold integer 0–256; relocation alignment power of two bytes; declared region name; non-empty table descriptors below |
| `arm-diode-v1` (`region`, `gc-tx`) | `body_base`, `scan_head`, `scan_tail`, `remap`, `remap_offset`, `mov_stock`, `mov_general`, `common_diodes`, `regions_by_name`, `region_warning`, `general_warning`, `bands` | hex base/words; signatures are non-empty arrays of `[hex word,hex mask]`, u32 and word&mask=word; remap offset nonnegative multiple of four bytes; one signature match only; region map below; warnings non-empty strings; band endpoints in integer Hz |
| `sdk-loader-v1` (`loader`) | `body_base`, `registry_sd_card`, `menu_draw_call`, `menu_tile_entry`, `recipe_builder`, `license` | hex base and word-aligned anchor addresses; builder `sdk/loader/build.py`; license `MIT (LICENSE)`; required registry/loader regions; only the stock identity owning this proved hook set is enabled |
| `loader-menu-v1` (`menu-tiles`) | `draw_call`, `command_entry`, `command` | hex word-aligned anchors and integer command id 0–255; availability describes loader MENU integration, not a general OEM bitmap editor |

Label descriptors have exactly `name` (string), `record` (positive byte stride),
`count` (positive row count), `field` (word-aligned pointer byte offset fitting the
record), `index_base` (nonnegative logical row number), `icon` (bool), `max_length`
(positive text byte count excluding NUL and icon), and one of `base` (word-aligned
hex address) or `locator`. A locator is `{anchor,index,next}`: ASCII strings in
consecutive records at `index` and `index+1`. Search all aligned body words; require
exactly one candidate satisfying both anchors. Bounds-check the entire record
array. Compare `max_length` to the actual longest text for each table family. Strip
and preserve one byte below `icon_below` when `icon` is true. The current table names
are `catalog`, `screen-title`, `screen-label`, `setting`; screen titles/labels are
visited interleaved by row, after catalog and before settings (§10.4). A future
radio must prove its encoding/font and renderer width instead of guessing a count.

For stock 1.41/1.42, `facts.coverage_tables` additionally records `space`, range
format/evidence and named `tables` descriptors `{addr,length,md5}` for the region
lookup, RX/TX pointer arrays, general-coverage tables and eight region TX tables.
Ranges are u32 little-endian inclusive-Hz pairs followed by `0xffffffff`; the length
includes that sentinel. These unmodified table locations are evidence metadata,
not write permission. Absent releases record `coverage_table_locations_unavailable`
with the reason; their existing selector signatures do not prove fresh offsets.

Coverage `regions_by_name` maps names to `{number, extra_diodes, code, plan}`: non-empty
market number/plan strings, an array of diode numbers, region code 0–15. The diode
strategy uses the documented D401-based scan-bit mapping; it is radio-owned.
`bands` has `rx_hz: [lo,hi]`, `general_tx_hz: [[lo,hi],...]`, `general_selector` (integer
selector). Ordered positive endpoints are inclusive integer Hz. The general table
is metadata for the restricted recipe, never a default selection. Recipe facts
from the original all-ten-release signature search are retained as signatures
where stock is absent; this records existing support without inventing new offsets.

Prove fields in this order:

1. Establish whole-file identity and header/model/release, complete component extents,
   every seal, and asset placement from updater trace or independently established
   layout. A low-entropy run is not evidence that the updater writes it.
2. Locate each header/table/hook by a unique signature, then cross-check pointers,
   dimensions, record stride/count, strings and destination domain. Record offsets,
   lengths and MD5 checks, and the search/trace in `evidence`. Do not check in slices.
3. Prove writable padding through static consumers and emulator writes, not zeros
   alone (§3). Prove free RAM against stacks, startup clears and a marker sweep.
4. Generate each supported feature separately and run `emu_check.py` against that
   **same release's** stock. Logos: follow uploaded header/pointer, compare generated
   pixels and removal/movement; labels: inspect relocated/in-place strings and icon,
   compare changed rows and untouched rows; menu/loader: exercise entry points;
   coverage: compare against the appropriate emulated board's band plan. In this job,
   restricted gc-tx is byte-tested only. No real radio, Pi, RF or network is involved.
5. Add per-feature hashes and emulator results to the conformance/report; do not
   call a feature emulator-verified before its check passes. If proof is missing,
   omit the feature and explain it. Never extrapolate logo offsets across releases.

### IC-7610 example: decode the whole domain slot before placing an asset

The IC-7610's `.dat` has three MD5-sealed domains: main CPU, sub/display CPU (D2) and
FPGA/DDC. Its logo, menu-tile bitmaps and OEM menu font are **in the container**, in the
D2 domain's slot: an appended resource and graphics package after D2's main image
(flash 0x180f4648 under the 0x18010000 prefix, 4,770,804 bytes), with SFNT faces at
0x18320004 and 0x18370004. Record those three asset classes as `container`, domain D2.

This corrects an earlier version of this section, which placed them on the sub CPU's
factory serial flash (IC6211) and reported `E_ASSET_NOT_IN_CONTAINER`. That came from
decoding only D2's main image and missing what is appended after it in the same slot,
the same miss that once hid the Front-CPU image in domain 1. It was found by an
independent re-run of D2's own loader (IC-7610 emulator, verify notes of 24 Nov 2026).
The lesson for every radio: a codec must account for every byte of each sealed domain
slot before a table may call an asset `factory`. `factory` placement needs positive
evidence, never the absence of a find.

A future codec can expose writable spaces in all three domains and implement
repack/re-seal. Until an IC-7610 emulator check proves each feature, its table carries
no features and every feature reports `E_NO_TABLE` ("awaiting emulator proof"). Do not
invent offsets or search arbitrary `.dat` bytes for visually similar data.
This example is a placement fact, **not** a shipping IC-7610 codec or enabled table.

### Required additions and tests

A radio contribution must provide one table per exact stock MD5, all asset placements,
codec registration and the inverse encoder/verification, strategy field definitions,
and a reason for every omitted feature. Add portable cases with input identity and
parameters, output MD5 and length for stock repack and every supported feature,
manifest/budget/capability expectations, all domain-seal checks, wrong-model/release
refusals, missing-feature/factory-asset refusals, overflow, atomic rollback and
non-overlapping order independence. Add emulator checks per release × feature and
protected-region preservation hashes. Run independent LZSS G1–G3, and applicable
radio-specific equivalents of G4–G7. A missing private stock must be SKIP. Committing
a hash generated without actually possessing and checking that input is prohibited.

## 16. Stable refusal codes and conformance

`RecipeError.code` is stable; detail text is diagnostic and may change. `ui_message`
is the short UI text below. The CLI prints `refused [CODE]: detail` and exits nonzero.
A port must compare codes, not translated text. Table/recipe validation runs before
writes; a refusal restores the recipe's entire state. Expectation checks precede
overlap checks, so an already changed nonzero padding write yields
`E_PADDING_NOT_ZERO`, while an expectation that matches followed by a second write
to a claimed range yields `E_OVERLAP`.

| code | UI message / trigger |
|---|---|
| `E_RECIPE` | The recipe is malformed or uses an unsupported field. |
| `E_HEX` | Use lowercase hexadecimal text in this field. |
| `E_EXPECT_TOO_LONG` | The recipe quotes too many original bytes; use a digest. |
| `E_REPLACE_LENGTH` | Replacement bytes must have the same length as expected bytes. |
| `E_EXPECT_MISMATCH` | The bytes do not match the recipe; choose the correct stock firmware. |
| `E_MD5_MISMATCH` | The data digest does not match; choose an undamaged stock file. |
| `E_PADDING_NOT_ZERO` | The declared free space contains data. |
| `E_OVERLAP` | Two operations write the same bytes; choose compatible recipes. |
| `E_BOUNDS` | The write is outside the declared writable region. |
| `E_BUDGET` | The build exceeds a storage or memory budget; use a smaller modification. |
| `E_WRONG_RADIO` | The recipe or table is for another radio. |
| `E_WRONG_RELEASE` | The recipe or table is for another firmware release. |
| `E_UNKNOWN_FIRMWARE` | No stock release table matches this file. |
| `E_CODEC` | The container format is invalid or has no registered codec. |
| `E_NO_TABLE` | This firmware has no proven table for the feature. |
| `E_ASSET_NOT_IN_CONTAINER` | This asset lives on factory flash and is not written by updates. |
| `E_TABLE` | The release table is malformed or its evidence does not match the file. |
| `E_RESTRICTED` | This recipe needs the operator restriction gate. |
| `E_GROUP` | Choose only one recipe from this group. |
| `E_PARAMETER` | A feature parameter is invalid or unsupported. |
| `E_OUTPUT_PATH` | Firmware output must stay in private storage or outside the repository. |
| `E_INTERNAL` | The encoded output failed verification; no output may be used. |

`E_UNKNOWN_FIRMWARE` means a build has no exact stock-MD5 table (including an
already modified file). `E_WRONG_RELEASE` means a validated recipe/table identity
does not agree with the loaded known stock; comparing MD5 alone is insufficient.
`E_RECIPE` covers schema/version/unknown keys, alignment and u32 limits;
`E_HEX` covers byte/address representation; `E_EXPECT_TOO_LONG` and
`E_REPLACE_LENGTH` distinguish the two replace-size validation errors.

The portable manifest is `tools/fwmod/conformance/cases.json`. Its adapter and full
case/action grammar are documented in `conformance/README.md`. It includes a wholly
synthetic two-domain, three-space codec registered only in tests, so each operation,
refusal, budget/atomic/order behavior and LZSS boundary can be tested without any
Icom file. Synthetic output hashes are computed independently from specified writes
and MD5 domain ranges. Private cases locate a stock by the whole-file MD5 recursively
and report **SKIP** when it is absent, never a successful test.

Run `python3 tools/fwmod/conformance/run.py --stock-dir /path/to/ic7300 --report result.json`.
Run it again against an empty directory to audit skipping. `table-capabilities` is
explicitly a metadata-only declaration query and is not a firmware-dependent test.
All implementations should emit PASS/SKIP/FAIL per case, fail their process if any
case fails, and preserve expected code and hash values. Existing G1–G7 were retained;
this refactoring changes neither compressor choices nor old supported recipe bytes.
