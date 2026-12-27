# IC-7300 firmware: what changed, release to release

Covers all 10 official releases held locally (v1.11–v1.42, `private/ic7300/versions/`,
`MANIFEST.tsv`). Built from `notes/{firmware-versions,container-format,base-loader,
firmware-update,eeprom-catalogue}.md`, `common/firmware/*.md`, `machines/ic7300/hw/fw_profile.c`,
`machines/ic7300/patches/make_logo_patch.py`, Icom's own release-note pages, and a fresh unpack of every
release with `tools/icom_fw` (`container.py`/`dsp_chunks.py`) run in this session — hashes below are newly
computed (SHA-256, truncated to 12 hex chars for readability; no firmware bytes are reproduced). The Icom
Docs session's three facts (bootstrap unchanged since 1.12, `size1` constant, SX3765 = the radio's project code) are taken as given and not re-derived.

## 1. Per-release container parts

| ver | bootstrap (flash `0x0`–`0x10000`) | main body (decompressed) | font1 (chunk1) | font2 (chunk2) | logo (chunk3) | DSP Program | DSP Data | FPGA |
|---|---|---|---|---|---|---|---|---|
| 1.11 | `a1e09e9` (unique) | 3,738,328 B, `5421015` | 174,528 B, `1b47286` | 25,636 B, `19d2af9` | 11,244 B, `2763183` | 163,592 B, `a982a75` | 720,648 B, `c27f381` | 847,169 B, `dd19db9` |
| 1.12 | `b2ceddd` | 3,738,328 B, `2c9f5fe` | `1b47286` (= 1.11) | `19d2af9` (= 1.11) | `2763183` (= 1.11) | 163,592 B, `7b991ba` | `c27f381` (= 1.11) | 853,193 B, `1403acb` |
| 1.13 | `b2ceddd` (= 1.12…1.42) | 3,738,328 B, `48e6ff7` | `1b47286` | `19d2af9` | `2763183` | 163,592 B, `3093818` | `c27f381` | 852,941 B, `4284e72` |
| 1.14 | `b2ceddd` | 3,738,328 B, `8a2b7d1` | `1b47286` | `19d2af9` | `2763183` | `3093818` (= 1.13…1.42) | `c27f381` | 859,412 B, `1f00713` |
| 1.20 | `b2ceddd` | 3,738,340 B, `1e9e3ae` | 175,656 B, `dfa4c6f` | `19d2af9` | `2763183` | `3093818` | `c27f381` | `1f00713` (= 1.14…1.42) |
| 1.21 | `b2ceddd` | 3,738,340 B, `ca2b986` | `dfa4c6f` (= 1.20) | `19d2af9` | `2763183` | `3093818` | `c27f381` | `1f00713` |
| 1.30 | `b2ceddd` | 3,738,340 B, `9f70958` | `dfa4c6f` | `19d2af9` | `2763183` | `3093818` | `c27f381` | `1f00713` |
| 1.40 | `b2ceddd` | 3,738,388 B, `91c44ef` | 176,700 B, `da035d1` | `19d2af9` | `2763183` | `3093818` | `c27f381` | `1f00713` |
| 1.41 | `b2ceddd` | 3,738,388 B, `9380582` | `da035d1` (= 1.40) | `19d2af9` | `2763183` | `3093818` | `c27f381` | `1f00713` |
| 1.42 | `b2ceddd` | 3,738,392 B, `4686728` | `da035d1` | `19d2af9` | `2763183` | `3093818` | `c27f381` | `1f00713` |

Striking, confirmed facts from this re-run (matches and sharpens `notes/firmware-versions.md`):

- **Bootstrap**: one hash for 1.12–1.42, a different one for 1.11 only — see §2.
- **Main body**: a different hash on every single release; the length changes on only three of the
  nine update boundaries (constant 1.11–1.14, then +12 B at 1.20, +48 B at 1.40 and +4 B at 1.42, as
  the table shows and the `length` word at file offset `0x1002c` of each `.dat` agrees), but the content
  hash differs even where the length doesn't (1.11–1.14 all 3,738,328 B but four distinct hashes) —
  every release really did touch the ARM image. (This sentence used to put the steps at 1.14, 1.20,
  1.40 and 1.42, contradicting its own table; corrected 22 Nov 2026 after the Icom Docs session's
  review.)
- **DSP Data**: byte-identical across all ten releases, confirming it was already frozen before
  the oldest release this project holds, not "frozen after 1.14" as `firmware-versions.md`'s older
  wording had it.
- **DSP Program**: three distinct images (1.11, 1.12, then one shared from 1.13 onward) — frozen
  one release earlier than FPGA, matching Icom's own 1.07/1.07/… DSP Program field.
- **FPGA**: four distinct images (1.11, 1.12, 1.13, then one shared from 1.14 onward).
- **font2 (chunk2)**: identical on every release, 1.11 through 1.42 — not flagged anywhere in the
  existing notes; this is new in this session. It's the slot `make_logo_patch.py` uses for its spare
  39 KB, which is consistent with Icom never having touched it either.
- **The splash logo (chunk3)**: byte-identical on every release — the three alpha masks (ring,
  "ICOM", "IC-7300") never changed across eight years of updates. A multi-version logo patch has
  nothing to special-case here; see §6.
- **font1 (chunk1)**: three distinct sizes/hashes, at the same boundaries `firmware-versions.md`
  already found from its size-prefix survey (1.11–1.14, 1.20–1.30, 1.40–1.42) — a different TrueType
  face or glyph set added with 1.20 ("English, German and French... for the Full Keyboard") and again
  with 1.40.

All ten containers' MD5-trailer checks on component0/1/2 passed (`md5ok: true` for every release),
confirming the `tools/icom_fw` extraction is correct across the whole set, not just v1.42.

## 2. The bootloader verdict

**Not identical across every version — but effectively frozen from v1.12 on.** 1.11's bootstrap
(flash `0x0`–`0x10000`, i.e. file bytes `0x2c`–`0x1002c`, per `base-loader.md`'s `0x2c`-shift
correction) hashes differently from every later release; 1.12 through 1.42 (nine releases, eight
years) all share one hash. `icom-docs/common/firmware/boot-chain.md`'s C5 check (comparing every
release it holds for all four radios) reaches the identical conclusion independently.

What changed at 1.11→1.12 is not separately decompiled in either repo. Nothing in Icom's release
notes for 1.12 mentions the bootloader (its two listed changes are "Audio processing improvement in
SSB mode transmission" and "Minor graphic update" — both main-image/DSP territory, see §7), so the
one-time bootstrap change at 1.11→1.12 most plausibly tracks something structural rather than a
feature (e.g. the version-string/size-table region the bootstrap file-slice includes, or a one-off
fix early in the product's life before Icom's process stabilised this file). This isn't confirmed by
disassembly diff in this session — flagged as open.

**What it means for update/recovery risk.** Every SD-card update passes flash `0x0`-`0x10000` (the
bootstrap) to the chunked writer first, `FUN_20024db8(file, 0, 0x10000, ...)` (`firmware-update.md:214`).
That is the same writer whose step 4 (`firmware-update.md:177-180`) `memcmp`s each 64 KiB chunk
against the current flash content and **skips the erase and program entirely when they match**. The
emulator run in `firmware-update.md:431` confirms it: "The boot region (0-0x10000) is skipped
because it's unchanged". So the bootstrap is always offered to the writer, but erased and programmed
only when it differs. In practice:

- **Between any two of 1.12-1.42**, the bootstrap is byte-identical (§1), so an update never rewrites
  it, and a power cut during the update can't damage the single-copy region. The risk lies only in the
  inactive body slot and the marker, which the old slot survives.
- **Moving to or from 1.11** (or installing a patched image that changes the bootstrap) does rewrite
  that one 64 KiB sector. A power cut in that window leaves the radio dark, with no fallback
  (`boot-chain.md`), and recovery needs JTAG or a flash programmer (`docs/RECOVERY-IC7300.md`).
- Patches should leave the bootstrap untouched (the GM4BRI logo patch does), so they inherit the safe
  case.

(An earlier draft of this report said the bootstrap was rewritten unconditionally. That misread
`firmware-update.md:214`'s "always" as "always erased"; corrected on 22 Nov after the Icom Docs
session checked it against the writer's code and the emulator run.)

## 3. Changed functions vs. Icom's release notes

Icom's own notes, fetched from `icomamerica.com/support/firmware_driver/{2389..2394,3248,3339,3944}/`
and `icom.co.jp/support/drivers/3616/` (1.11):

| → ver | Icom's stated changes | Matched to icom-emu/icom-docs named code? |
|---|---|---|
| 1.12 | SSB TX audio processing; "Minor graphic update" | Not matched to a named function in either repo. See §7 for whether this explains 1.11's dim-screen bug. |
| 1.13 | FM TX audio S/N ratio | Not matched; DSP Program hash changes at this boundary (§1), consistent with an audio-path fix living in DSP code rather than the ARM main image. |
| 1.14 | Spectrum-scope spurious signal (Fixed mode), scope flicker/accuracy; CI-V USB↔REMOTE Transceive Address setting fix; spurious OVF at TX end | Not matched to specific functions. `kernel-rtos-history.md` records a general-purpose `CI-V USB`/`REMOTE Transceive Address` menu-label string existing in the shared label pool, but no static path from that string to a menu-item index was found in that session, so it can't be cited as the fixed code here — flagged as a lead, not a match. |
| 1.20 | MIC+USB combination modulation input; Full Keyboard language selection (EN/DE/FR); 70 MHz band edges | font1 (chunk1) changes size/hash exactly at this boundary (§1) — consistent with new keyboard-layout glyphs being added, a real, independently-observed correlation, not a function match. |
| 1.21 | "Production process improvement. No changes in user operations." | No functional change expected or found; main body hash still differs (build-id/compiler-metadata-only change is the working assumption, not verified). |
| 1.30 | SSB data-mode passband widened to 100–2900 Hz; USB SEND/Keying active immediately on connection | Not matched. |
| 1.40 | Spectrum-scope Scroll mode, SPAN/EDGE popups, 4 FIX EDGE slots, per-band REF level, RS-BA1 scope; FT8 Preset; multi-function dial reassignment + indicator; front/MIC key customisation; CI-V USB port default change | font1 changes again at this boundary (new indicator/customisation UI text very plausibly needs new glyphs) — correlation only. |
| 1.41 | New set item for non-PTT mic keying detection; Spectrum scope REF-level-in-Center-mode-during-TX fix; settings-preservation note | Not matched. |
| 1.42 | IC-PW2 linked tuning/interlock; Manual All Reset via CLEAR+V/M-at-power-on or external DC | `kernel-rtos.md:473,499` names `all_reset_system_mode_action` / `partial_reset_system_mode_action`, reached from the cold-boot reset-mode decision tree (`FUN_200291d8`) that already reads front-panel status bits. This is a **plausible** match for the 1.42 CLEAR+V/M reset feature by name and by what it does (full-vs-partial reset decision at boot), not a confirmed diff against 1.41's equivalent code — no byte-for-byte or capstone comparison of that function across the two releases was done in this session. |

Honest limit: genuine function-level matching (capstone disassembly of each release's main body,
diffed function-by-function, in the style `fw_profile.py` already does for a handful of fixed
addresses) was not attempted for the whole image across all 9 version boundaries in this pass — that
is realistically a multi-hour-per-boundary job (10 releases × a ~3.7 MB ARM image each, no existing
per-version Ghidra projects beyond 1.42). What's reported above is what the two repos' *existing*,
already-named code could honestly be tied to from release notes plus the component-level hash
boundaries in §1; everything else is marked unmatched rather than guessed.

## 4. EEPROM/settings layout

| ver | format signature at EEPROM `0x3e80` |
|---|---|
| 1.11–1.14 | `SX3765 V3.41-000` |
| 1.20, 1.21 | `SX3765 V4.41-000` |
| 1.30 | `SX3765 V4.61-000` |
| 1.40 | `SX3765 V4.71-000` |
| 1.41, 1.42 | `SX3765 V4.81-000` |

Read from each release's image: the native signature is the string straight after `SX3765 V0.30-000`
(1.42: `0x2018d796`, the one `FUN_2002b29c`'s power-up gate compares `0x3e80` against, see
`notes/eeprom-catalogue.md`). Don't confuse it with the `SX3765 V4.xx-000` build tag at the very start
of the body (`0x20005040`), which changes every release (1.14's is V4.32). This table gave 1.14 as
V4.41 until 22 Nov 2026, when the Icom Docs session's review caught it. The emulator agrees: 1.14 switched on over a V4.81 EEPROM rewrites `0x3e80` as V3.41, and
1.30 as V4.61 (the downgrade test below). The format moved four times in nine updates (1.20, 1.30,
1.40, 1.41) while the *main body* hash changed every time, so the EEPROM format and the main-image
build are versioned independently. Each image also holds a list of the format strings up to its own
(1.42: V3.41, V4.41, V4.61, V4.71, V4.81); they are the upgrade converter's table, below.

**Upgrading converts; downgrading resets.** Until 22 Nov 2026 this section said any signature
mismatch rewrites the EEPROM with defaults. That was true only of downgrades, the one direction that
had been run. An upgrade carries the settings forward.

*Emulator.* `machines/ic7300/tools/eeprom_upgrade_check.py` switches an old release on over a private
EEPROM (it rewrites it in its own format), sets over CI-V values no default matches (MY CALL
`1A 05 0091`, SET items `0002` SSB RX bass, `0021` beep level, `0026` TX delay HF, memory 07 with
frequency, mode and name, VFO A's frequency and mode), switches it off with POWER held, then switches
1.42 on twice over the same file and reads everything back. Run 22 Nov 2026 on the build host:

| path | format change | bytes 1.42 changed | every setting above |
|---|---|---|---|
| 1.14 → 1.42 | V3.41 → V4.81 | 3,049 | kept, both switch-ons |
| 1.30 → 1.42 | V4.61 → V4.81 | 3,057 | kept, both switch-ons |
| 1.40 → 1.42 | V4.71 → V4.81 | 1 (the signature's digit) | kept, both switch-ons |

The signature is V4.81 afterwards and the `0x3ec0` adjustment block is untouched on all three. The
1.40 row means V4.71 and V4.81 share a layout and that step is a re-stamp. The frequency, which the
radio writes only at power-off (the `0x2000` ring), arriving intact shows the clean switch-off on the
old release reached the new one. Emulator only; not tried on a radio, and only these nine settings,
not the whole menu.

*Static (1.42 body, capstone, base `0x20005000`).* The cold-boot hook `0x20029308` calls `0x20024738`,
which reads the 16 bytes at `0x3e80` and compares them with the first four entries of a five-entry
table at `0x2018d1c0` (20 bytes each: signature pointer, struct size, three functions):

| entry | signature | size | +8 (forward) | +0xc | +0x10 (EEPROM loader) |
|---|---|---|---|---|---|
| 0 | V3.41 | `0x1a84` | `0x2006cc3c` | `0x2006d380` | `0x2006cb84` |
| 1 | V4.41 | `0x1a88` | `0x2006dba4` | `0x2006e314` | `0x2006daf0` |
| 2 | V4.61 | `0x1a88` | `0x2006eb28` | `0x2006f79c` | `0x2006ea74` |
| 3 | V4.71 | `0x2020` | `0x200702e4` | `0x20070a74` | `0x20070218` |
| 4 | V4.81 | `0x2020` | `0x2002444c` (checksum only) | — | — |

On a match it calls that entry's loader, which reads the old layout's blocks (V3.41's: `0x40`/`0x129c`,
`0x12e0`/`0x338`, `0x1620`/`0x468`, `0x3e44`), then `0x200244f8`, which walks the table from the
matching entry onwards calling each `+8` function in turn. Each of those copies the struct field by
field into the next layout and takes the address of the *next* signature, kept inline in its own code
(V3.41's at `0x2006cce0` → "V4.41" at `0x2006d0bc`; V4.41's → "V4.61" `0x2006e020`; V4.61's →
"V4.71" `0x2006efa0`; V4.71's → "V4.81" `0x2007077c`). So it is a chain of one-step up-converters,
not a set of parsers. If the struct then reads V4.81 it is copied to the live settings (`0x203a2ff8`);
`0x20029308` then writes `0x3e80` as sixteen `FF`s (`0x200291a8`), copies the settings regions into RAM
(`0x200247d4` → `0x20022650`), and stamps V4.81 (`0x20029188`), so a switch-off mid-conversion
leaves an invalid signature, not a half-converted V4.81. The `+0xc` functions each take the address
of their *own* entry's signature: by their shape, the down-converters behind SET > SD Card > Save Form
in an older format (inferred, not traced). `0x200245d8`, which loads a settings file from the SD card,
runs the same `0x200244f8` chain with its checksum on, so a file saved by an older release is
converted the same way. A signature in none of the five entries (a newer release's) matches nothing
here; what an older release does with a newer format is below.

**Downgrading.** An older release that finds a *newer* format at power-up clears the power-good bit at
`0x3e00` and waits for POWER; once pressed, it rewrites the EEPROM in its own (older) format with its
own defaults: **settings are reset on a downgrade**, not re-interpreted.
**The adjustment block at `0x3ec0` survives** (the per-radio calibration: S-meter, Po, ALC and SWR
curves). `machines/ic7300/tools/eeprom_downgrade_check.py` fills `0x3ec0..0x3f73` with a distinctive
non-zero pattern, switches 1.42 on and off with POWER, then switches an older release on and off on the
same EEPROM file. Run 22 Nov 2026 on the build host: 1.42 → 1.14 rewrote 3,422 bytes (signature now V3.41) and
1.42 → 1.30 rewrote 3,429 bytes (V4.61), and both left the block byte-identical. That is the emulator's
EEPROM (a plain byte store) and these two releases; not tried on a radio, nor for whether the older
release reads the block the same way the newer one wrote it. Writing an old signature onto
newer-format contents was tried and found wrong: the release reads them as its own layout and the main
screen comes up garbled. Icom's own 1.41 release note says the same from the other side: *"preserves
settings and memories when upgrading from 1.40 or later, though reverting to 1.41 from newer versions
may reset them"*. The emulator shows the preservation reaching further back than that note claims,
to 1.14's V3.41.

## 5. CI-V command table across versions

`sdk/api/serial-civ.md` documents the table fully for v1.42 only: `g_civ_cmd_table`, 43 entries ×
8 bytes, one per command byte `0x00`–`0x2A`, cross-checked entry-by-entry against the real manual
(every unimplemented slot matches a documented gap). **No cross-version diff of this table exists in
either repo, and none was produced in this session** — the table's RAM address moves release to
release exactly like every other address `fw_profile.c` tracks (§6), so finding it per release needs
the same "find by surrounding code" technique `fw_profile.py` uses for its handful of addresses,
repeated for this structure across 9 more builds. Given Icom's own release notes list no new CI-V
commands for any version in this set (the IC-PW2 features in 1.42 are stated as SET-menu items,
not phrased as new CI-V commands, though IC-PW2 linkage plausibly implies one), this is flagged as a
real, open gap rather than answered.


**Update (22 Nov, from the Icom Docs session):** the per-release table has since been read from the
decoded images of all ten releases. It grows from 137 to 143 entries between 1.11 and 1.42, and no
entry is removed. The method and the per-release counts are in common/civ/civ-engine.md
and command-reference.md. One open discrepancy: `27 1C` is in the 2021 manual and in 1.42's table,
but the emulator's CI-V sweep recorded it as "not an IC-7300 command". Either the sweep is wrong, or
the handler needs a state (scope mode, the USB port) that the sweep didn't set up.

## 6. What a patcher can rely on, and what a multi-version logo patch needs

Stable across all 10 releases (confirmed in §1 and the cited notes, not just at 1.42):

- Container layout: version string at `0x0`, `size1..size7` at `0x10`, body slot at `0x10030`
  (`size1` itself is byte-identical across every release), chunk1/2/3 fixed offsets
  `0x21002c`/`0x24002c`/`0x25002c`, and the `size1`-relative component0/1/2 offset formula.
- The EEPROM parameter-ID convention (IDs like `0x3e80`, `0x3e00`, `0x3e44` keep their meaning;
  only the *content* at `0x3e80` changes) and the generic get/set API addresses' *role*, not their
  address.
- The splash logo (chunk3) itself: byte-identical pixels on every release, so a logo patch's target
  data never differs version to version.
- The MD5-only, unsigned update-integrity scheme (§8) — true for every release this could be checked
  against, since it's the same mechanism firmware-update.md traced once and no release note anywhere
  in §3's table claims a security-relevant change.

What moves, confirmed directly by `fw_profile.c`'s per-release table (built today from booting 1.11
through 1.42 in the emulator): **every RAM/flash address of code and most data** — `version_addr`,
the SCIF3 front-panel pointers, the SCIF5/DSP structure pointer, the S-meter calibration address and
even the UI tick address, all differ release to release (1.30's value for 1.42's DSP pointer address
lands in the *middle of an unrelated function* — picking it blind would corrupt a reply, exactly the
failure mode a version-blind patch would hit). `make_logo_patch.py`'s own docstring states the same
constraint directly: it accepts only 1.42 because the renderer call site (`0x2009060c`), the mask
header addresses (`0x20328d34`/`4c`/`64`) and the image table (`0x20335228`) are all 1.42 literal
addresses, and the tool explicitly checks every byte against its stock 1.42 value before patching,
refusing any other version.

**What a multi-version logo patch needs**: since the *data* (chunk3's masks, font2's slack) and the
*container offsets* are identical on every release (§1), the only real per-version work is relocating
four code-side literals — the splash-renderer call site, the three mask-header addresses, and the
`x`/`y` placement immediates — the same "find each 1.42 address's 1.42-surrounding-code pattern in the
other release" technique `fw_profile.py` already uses for its handful of addresses, extended to these
four/five sites, repeated once per release boundary that actually changed the main body (effectively
all 9, since §1 shows every release's main-body hash differs). This is tractable but not yet
done — `fw_profile.c`'s own comment states plainly that only 1.42 is modelled at that detail today.

## 7. Bug fixes, hardware/timing quirks, and the emulator

- 1.14's fix ("spurious signal in Fixed-mode Spectrum scope... eliminated") and FPGA's hash changing
  at exactly that boundary (§1) is consistent with the fix living in FPGA logic rather than ARM code —
  a real candidate for "the emulator doesn't need to model this at all, since it's inside the FPGA
  image the emulator never executes," but not confirmed by tracing the actual FPGA bitstream (opaque,
  Altera-compressed, per `container-format.md`).
- 1.13's "FM TX audio S/N ratio" lands exactly on the one release where DSP Program's hash changes
  independently of FPGA's (§1) — again consistent with a DSP-side fix, same caveat.
- **1.11's dim-screen failure: OpenVG model bug, resolved 25 Nov 2026.** The original
  `fw_smoke_all.sh` reproduced FUNCTION/EXIT leaving 6.7% changed in both boot paths.
  The diff contains 8,657 pixels within the half-open box `(2, 1, 361, 146)`: the frequency
  digits, USB mode badge, TX legend and parts of the filter/meter graphics. Nothing from
  the FUNCTION tiles remains. White becomes approximately RGB `(115, 113, 115)` (45%).
  These were off-tree screenshots; no artwork or captured command lists are tracked.

  In 1.11, `0x20072258` passes pixmap format selector 2 to `0x2006d404` (call at
  `0x20072260`) for the 960×552 backing surface. The equivalent 1.12 instruction at
  `0x20072184` passes 0 to `0x2006d330` (call at `0x2007218c`). The 1.11 live GPU stream
  targets ARGB format `0x41`. Its **normal** image shader has an extra prologue followed
  by an image load; its **multiply** shader shares that prologue. The prologue emitter
  is at `0x201519fc` (word assembled at `0x20151a12`–`0x20151a1e`); the normal image-load
  emitter is at `0x201535b6`–`0x201535c6` (1.11 Thumb addresses). The main-screen draw at
  `0x20074cc8` and FUNCTION draw at `0x20076308` correspond to `0x20074bf4` and
  `0x20076234` in 1.12; their high-level draw paths did not explain the dimming.

  `hw/rza1/openvg.c` recognized only the shorter normal shader. It treated the ARGB
  normal form as multiply and consumed stale paint: FUNCTION's last disabled button
  leaves RGB paint at 0.45, which then tints normal images on EXIT. The model now recognizes
  the image-load word after the shared prologue as well, while retaining real multiply
  draws. No DSP/FPGA reply, version tag or per-release gate is involved. A minimal
  boot → FUNCTION → EXIT gives **0.0%** after the fix (7.45% before, with the untuned boot
  screen); the full sweep restores **0.0%** after FUNCTION on every release in both modes.
  The firmware-free image-mode qtest fails on the original renderer and passes on the
  fixed one, including multiply draws with the same prologue. The former grey-digit
  MENU/EXIT workaround in `fw_smoke.py` is removed; the 1% return threshold is unchanged.
  This explains the emulated failure; it does not establish what Icom meant by its 1.12
  “Minor graphic update” release note. Earlier speculation is preserved in
  `firmware-versions-diff-history.md`.
- No other release-note item in §3 was traced to specific quirky hardware/timing behaviour in this
  session.

## 8. Update and integrity checks

**No version in this set adds or tightens verification.** `firmware-update.md`'s trace (done against
v1.42, the mechanism not separately re-derived per release in this session) found the checksum
algorithm is plain, textbook MD5 — confirmed by its exact standard IV constants — read from the same
attacker-controlled update file as the payload it covers, with no keyed MAC, no signature, and no
slot-marker check beyond the literal 16-byte tag match already documented in `boot-chain.md`. None of
the ten release notes fetched in §3 mentions security, encryption, or verification in any form, and
the mechanism (file layout, checksum placement at `size1+0x2c`, marker at `0x187f0000`) is identical in
shape across every release per the container-format evidence in §1 (`size1` itself never changes).
Absent a per-release disassembly diff of `firmware_update_main` itself (not done here, same scope
limit as §3), the honest statement is: **no evidence of any version adding integrity checking was
found, and the release notes give no reason to expect one** — not a proof that none exists.

---

Files consulted: `notes/{firmware-versions,container-format,base-loader,firmware-update,
eeprom-catalogue}.md`, `sdk/api/serial-civ.md`, `machines/ic7300/hw/fw_profile.c`,
`machines/ic7300/patches/make_logo_patch.py`, `common/firmware/boot-chain.md`,
`private/ic7300/versions/MANIFEST.tsv`. Hashes/sizes in §1 were generated in this session by
running `tools.icom_fw.container.parse` and `tools.icom_fw.dsp_chunks.extract` against all 10 release
files under a scratch directory (deleted afterward); no Icom bytes are reproduced above.
Release notes were fetched live from Icom's own download pages (ids 2389–2394, 3248, 3339, 3944 on
icomamerica.com; 3616 on icom.co.jp) on 2026-11-22.

**Open items for a future session**: a real capstone/Ghidra function-level diff of the main body
across all 9 version boundaries (§3), and locating `g_civ_cmd_table` in each pre-1.42 release the
same way `fw_profile.py` locates its handful of addresses (§5). The dim-screen model bug is
resolved (§7).
