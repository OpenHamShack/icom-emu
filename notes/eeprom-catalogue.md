# EEPROM parameter catalogue (living document)

Started per user request while chasing D419 (see [[diode-matrix]]) — in
case some diode bits are read from the EEPROM-persisted value rather
than the live RAM scan result we've been tracing. Also useful as a
standalone reference: the generic EEPROM get/set API
(`FUN_2001e510`=get, `FUN_2001e484`=set, both `(param_id, dest, length)`)
has **73 total call sites** to the getter alone — this catalogue tracks
what we've identified from sampling them, not an exhaustive list.

**Methodology**: check the instructions immediately before each `bl
0x2001e510`/`0x2001e484` for the literal parameter ID (`r0`) — usually a
`mov`/`movw r0,#imm` right before the call. Add entries here as more get
identified. Numeric IDs below are hex unless stated otherwise.

## Confirmed parameter IDs

| ID | Length | Purpose | Source |
|---|---|---|---|
| `0x3e44` | 4 bytes | Diode-matrix scan result (see [[diode-matrix]]) — confirmed read/written from **at least 2 separate places**: `sync_diode_matrix_to_eeprom` (read-compare-write-if-changed) and `FUN_2006cb84` (read-only, as part of loading a combined settings struct) | Directly traced |
| `0x3e40` | 1 byte | A *separate* small selector (0-7 range, resets to 0 if ≥8) — indexes an 8-entry×8-byte table (`DAT_2006cc38`→`0x2019e7d0`) to pick yet another parameter ID+length pair to load. Purpose of the selector itself not yet traced — worth checking if this is actually the *real* "which region/variant" driver rather than (or in addition to) the diode-derived region code | `FUN_2006cb84` |
| `0x3e80` (`16000` decimal) | 16 bytes | A format/version signature — compared against up to 4 known signatures in a table (`FUN_20024738`) to select which settings-parser function to call (`FUN_2006cb84` is one of them). Read first in `FUN_2006cb84` too. **Real reference strings read directly from ROM (2026-09-08, `machines/ic7300/` RIIC2 work)**: `FUN_20024738`'s own 4-entry table (`DAT_20024a28` → `0x2018d1c0`) holds `"SX3765 V3.41-000"`/`"V4.41-000"`/`"V4.61-000"`/`"V4.71-000"` (each paired with its own handler function pointer, `0x2006cb84` for the first). **Separately**, `FUN_2002b29c`'s own cold-boot-vs-power-state branch gate (`machines/ic7300/README.md`'s RIIC2 thread) compares this same signature against a *different*, newer reference — `"SX3765 V4.81-000"` (`DAT_2002a08c` → `0x2018d796`, via `FUN_20029224`) — the apparent *current native* format version, and its first 7 bytes against `"Partial"` (`DAT_2002a098` → `0x2018d77f`, via `FUN_20029270`) | `FUN_20024738`, `FUN_2006cb84`, `FUN_20029224`, `FUN_20029270` |
| `0x3e00` | 1 byte | Read early in cold boot by `FUN_2002b274` (called from `FUN_2002b29c`); its top bit (`>>7`) feeds directly into the cold-boot-vs-power-state branch decision (see `machines/ic7300/README.md`'s RIIC2 thread) — purpose/expected value not otherwise traced yet | `FUN_2002b274` |
| `0x3fc0` (`16320` decimal) | 16 bytes | Another format/version-shaped signature, compared against `"SX3765 V0.30-000"` (`DAT_2002a088` → `0x2018d786`) — found 2026-09-08 tracing `FUN_2002b29c`'s branch-decision inputs (`FUN_200291d8`), previously undocumented here | `FUN_200291d8` |
| `0x3df0` | 16 bytes | A fourth format/version-signature slot, this one **written** (not read) — `cold_boot_hw_init` calls a tiny wrapper (`FUN_20029198`, sole caller confirmed via `references_to`) that stamps the fixed ROM literal `"SX3765 V0.9H-000"` (`DAT_2002a090` → `0x2018d7a6`) here via `FUN_2001e484` (the *write*-side chunking wrapper — see the `machines/ic7300/` correction below). An even older-looking version string than the other three catalogued here (`V0.30`/`V4.x1`/`V4.81`) — plausibly a legacy-compatibility marker stamped once per cold boot, not read back anywhere traced so far. Found 2026-09-10 (`machines/ic7300/` GDB-artifact investigation, README.md's Status section) — confirmed via a GDB-free live capture to fire exactly twice per boot (~44ms apart), matching its single static call site; an earlier live-GDB trace had wrongly suggested a periodic ~83ms re-read here, since retracted | `FUN_20029198` |
| `0x40` | 0x129c (4764) bytes | Large settings block, purpose not traced | `FUN_2006cb84` |
| `0x12e0` | 0x338 (824) bytes | Settings block, purpose not traced | `FUN_2006cb84` |
| `0x1620` | 0x468 (1128) bytes | Settings block, purpose not traced | `FUN_2006cb84` |
| `0x1a78`-`0x1a81` (skips `0x1a7b`) | 1 byte each | A sequential cluster of related single-byte settings, loaded together into consecutive struct offsets — purpose not traced, but the pattern (skip one ID) suggests one slot is reserved/unused | `~0x2000a8c4` area |
| `0x18d`, `0x1bb`, `0x1d6`, `0x1d9` | various | Standalone individual settings seen in one function, purpose not traced | `~0x2001e5d8` area |

## TX adjustment block 0x3ec0, bytes +0xaf..+0xb3 (2026-12-27)

The 0xb4-byte block at EE 0x3ec0 is loaded into RAM at 0x203dee04; its shadow is 0x20390b50. Its
layout, as far as it is known, is in `machines/ic7300/tools/build_riic_eeprom_image.py`
(`tx_adjust`). Its last five bytes (EE 0x3f6f..0x3f73, RAM 0x203deeb3..0x203deeb7) have **no
reader in v1.42**, apart from the copies that move the whole block.

- *Read*: no literal or base+offset load reaches RAM 0x203deeb3..b7 or shadow 0x20390bff..03,
  and no literal 0x3f6f..0x3f73 occurs in code.
- *Read*: the ADJUST MODE item records cover the bytes before them. The type-9 records at
  0x20198804..0x20198854 cover +0xa3..+0xad, and the record at 0x20198474 covers +0xae. That is
  the tuner's IREFV per tuner band. The tuner-band index (band table 0x2019b9e8, byte 0x14) is
  never above 11, so 0x2002c82c reads at most +0xa3 + 11 = +0xae.
- *Emulator* (`dac_civ_trace.py --watch-kind 3`, a build host, the five bytes seeded A1..A5). The run went
  through boot, band changes, dial, mode, PTT, RF POWER, REF Adjust, ADJUST MODE, TX/ID and DRIVE.
  - A read watchpoint on RAM 0x203deeb3:5 never fired.
  - One on the shadow fired 8 times, every time in the block copy routine 0x2017c736, copying
    shadow to RAM. It fired twice per copy (8 and 4 bytes, the tail of a larger copy). That
    happened twice at boot (0x2002b0e4 and 0x2002b254 via 0x2002b554) and twice more through
    0x20006f74 from 0x2002ef48.

*Inferred*: spare space at the end of the block. A 70 MHz tuner band is the obvious thing it might
have been kept for, but the IC-7300's tuner does not cover 70 MHz. The emulator's image fills the
bytes with 128 along with the IREFV bytes. That is harmless, and it is kept so derived images do
not change.

## Discovered mechanism: versioned settings format with multi-parser dispatch

`FUN_20024738` reads a 16-byte format signature (ID `0x3e80`) and
compares it against up to 4 stored reference signatures in a table
(`DAT_20024a28`), each paired with a handler function pointer. On match,
calls that handler with the destination struct pointer (`DAT_20024a2c`,
resolves to `0x203b31e0`) as its argument. `FUN_2006cb84` is one such
handler — loads a combined settings struct (~0x1a80 bytes) from several
EEPROM parameters at once, landing the diode value at struct offset
`+0x1a7c` (i.e. `0x203b4c5c` for the currently-active struct instance).

This strongly suggests **the EEPROM layout has been revised across
firmware versions**, with this dispatch mechanism handling
backward-compatible loading of older formats — worth keeping in mind
for any future work touching EEPROM layout assumptions.

**Update (22 Nov 2026, `machines/ic7300/`):** it is an upgrade converter, not a choice of parsers.
The table at `0x2018d1c0` has five 20-byte entries (V3.41, V4.41, V4.61, V4.71, V4.81: signature,
struct size, three functions); `FUN_20024738` matches the first four, calls that entry's EEPROM
loader (`+0x10`; `FUN_2006cb84` for V3.41), then `FUN_200244f8` runs each later entry's `+8`
function in turn, each converting the struct one layout forward and stamping the next signature,
until V4.81. The emulator confirms 1.14, 1.30 and 1.40 settings survive into 1.42. Details:
`machines/ic7300/notes/firmware-versions-diff.md` §4.

**Not yet resolved**: no consumer found reading the struct field at
`+0x1a7c` (or the computed absolute address `0x203b4c5c`) elsewhere —
checked, no references either way (same recurring indirect-access
pattern as most of this codebase). The 10 references to the struct base
pointer (`DAT_20024a2c`) are all clustered within the loader mechanism
itself (`0x20024528`-`0x200247b8`), not spread to external consumers.
D419 (bit 6) remains unconfirmed via **this specific path** — but note
D419 itself was confirmed via a different route in a later session:
[[diode-matrix]]'s "D419/D422 resolved" finding is `FUN_2003bd34`/
`FUN_2003be94` reading the live scan-value bit directly, not this
EEPROM struct field, so this dead end and that resolution don't
conflict — they're two different access paths to the same bit, and
only one of them ever had a consumer.

## Next steps if continued
- Sample more of the 73 `FUN_2001e510` call sites (only ~15-20 checked
  so far) — particularly the still-unchecked clusters at
  `0x2004c...`/`0x2004d...`, `0x2006d.../0x2006e...`, `0x2007...`.
- Trace `DAT_2006cc38`'s 8-entry table (the `0x3e40`-selector-indexed
  one) — could reveal a *second* region-variant mechanism distinct from
  the diode-derived region code.
- If a diode bit's consumer keeps eluding static tracing, this catalogue
  is exactly the kind of thing worth cross-checking live via JTAG
  (watch EEPROM parameter reads by ID, see what touches `0x3e44` or
  nearby IDs) once hardware access exists.
