# IC-9700 firmware across all 31 official releases

Cross-version analysis of every IC-9700 update Icom offers (E 1.05-1.31 and 1.50; J 1.02-1.50;
files and sources in private/ic9700/firmware/). Static analysis of the containers
and the decoded main images (SQ6EMM's decoder; function fingerprinting with Capstone), plus
what the emulator boots (bring-up.md gate 24). No Icom bytes here: addresses, sizes, hashes
and short identifiers only. Claims are tagged [confirmed: how] or [inferred]. Done by two
research agents on 22 Nov 2026; their scripts and full tables are in the 9700 worktree's
scratch/agents/fwdiff-a and fwdiff-b.

## Summary

- **Bootloader: never changed.** The first 64 KiB (bootstrap + loader) is byte-identical in
  all 31 releases, and the updater rewrites that sector only when it differs, so an
  official-to-official update never touches it. SQ6EMM's single-copy loader write happens
  only when his loader goes on or an official file restores the stock one.
- **Update checks: never tightened.** Magic and model bytes, a version compare per unit and
  a plain MD5 per part, identical in every release. No signature, no CRC, no downgrade
  protection. E and J refuse each other unless a "universal" code is present (code, not
  tested).
- **Settings: seven layouts.** Up to 1.30, a layout change on upgrade reset all settings. From
  1.31, the firmware converts any older layout it knows (checked on the emulator: 1.30 to 1.31
  and 1.24 to 1.31 kept settings), as Icom's 1.31 note says. A downgrade across a layout change
  still resets [inferred]. Calibration area not found.
- **Container:** three MD5-checked parts: main flash image, sub-CPU pair, IC331 content
  (DV-DSP and FPGA). The sub-CPU firmware never changed in any official release; the front
  CPU (2.00-000) and the fonts never changed either.
- **Code:** the big feature releases are 1.10, 1.20 (+918 functions), 1.30, 1.40 and 1.50.
  1.23 to 1.24 changed only version text: its "1.2 GHz TX quality" fix was FPGA-only.
- **CI-V:** the command table grows from 188 to 192 entries and nothing is removed
  (1A 0B in 1.20, 27 20 in 1.30, 1A 0C in 1.40, 1A D7 in 1.50); E and J are identical.
- **Anchors:** almost nothing keeps its address across releases (about 0.6% of functions,
  all start-up code); J builds sit 0x10 after E beyond about 0x20010000. Patches and the
  ICAP runtime have to locate their sites per build; both ICAP hook calls were found in all
  31.

## 1. Container and its parts

`.dat` layout, the same in all 31 files [confirmed: sizes add up exactly, MD5s match in all 31]:

| Offset | Content |
|---|---|
| 0x00 | magic `33 99 11 33` |
| 0x04 / 0x0c / 0x14 / 0x18 | unit versions: front CPU (8), sub CPU/"region" (8, zero in J), DV DSP (4), FPGA (4) |
| 0x1c..0x37 | LE32: main-domain length (0x800000), aux1 stored/decoded, aux2 stored/decoded, aux3 stored/decoded |
| 0x38 | **main domain** (autokey), then MD5 of it |
| | **aux1 + aux2** (one autokey domain), then MD5 over both; J files omit both and leave 16 zero bytes |
| | **aux3** (autokey), then MD5 of it |
| end-18 | main version (`5.43-E00` etc.), `1.00-000`, model `39 13` |

What each part is:
- Main domain = 64 KiB bootstrap+loader, then one slot: main LZSS, the graphics pack, and fixed blobs.
  The fixed blobs are the front-CPU firmware (two LZSS streams at +0x3e0000/+0x3e4000, with strings
  `ICOM3913F` and `2.00-000`), a TrueType font at +0x3f0000 (0x3a2584 bytes), a small TTF at +0x7e0000,
  a bitmap at +0x7ec000, and a `SX3913 V1.00-000` tag in the slot's last 16 bytes
  [confirmed: decode and TTF tags; "front CPU" inferred from the strings].
- aux1 (0x8000, a Cortex-M flash image) and aux2 (0x508, a Thumb RAM stub) are the **sub CPU**, the SCIF3
  unit that reports `2.10-E00` [inferred: they are verified only when that version differs, see 8].
- aux3 (decodes to about 9 MB) is the **IC331 content**: DV-DSP boot at 0 (0x14b0), DV-DSP firmware at
  0x10000, an `ICOM2000…` block at 0x3fffc (0xa915c), the FPGA version tag at 0xffff8 (for example
  `32701080` for 3.27), and the FPGA bitstream at 0x100564.

Parts that are **byte-identical in all 31 files** [confirmed: sha256]: bootstrap+loader (first 64 KiB),
front-CPU blobs (front CPU 2.00-000 throughout), both fonts, the bitmap, the slot tag, and the aux3
`ICOM2000` block. The sub CPU (aux1/aux2) is identical in every E file and absent from every J file,
so no official file has ever changed the sub CPU. E and J files of the same version share the
graphics pack and aux3. Main differs between E and J.

| Ver | hdr DSP/FPGA | main (sha, bytes) | gfx pack (sha, bytes) | sub CPU aux1+2 | DV-DSP boot | DV-DSP fw (sha, bytes) | FPGA tag+bitstream (sha, bytes) | changed vs previous same-region file |
|---|---|---|---|---|---|---|---|---|
| 1.05-E | 3.03/3.08 | 741141df 0x399948 | aaee624c 0x239d14 | d8ecb9e9/7d3ffd37 | e9e9336d | 18674f85 0x290fc | 776c5003 0x7d62e1 | (first) |
| 1.06-E | 3.13/3.11 | d77613a1 0x399a48 | aaee624c 0x239d14 | d8ecb9e9/7d3ffd37 | 893eaca1 | 69fa0e5c 0x290fc | e01dfc7b 0x7d62ed | main, dspb, dspf, fpga |
| 1.10-E | 3.13/3.11 | 0081ef9a 0x39eb10 | 3d0d49ae 0x239f14 | d8ecb9e9/7d3ffd37 | 893eaca1 | 69fa0e5c 0x290fc | e01dfc7b 0x7d62ed | main, gfx |
| 1.11-E | 3.13/3.11 | 067cb84a 0x39ebf0 | 3d0d49ae 0x239f14 | d8ecb9e9/7d3ffd37 | 893eaca1 | 69fa0e5c 0x290fc | e01dfc7b 0x7d62ed | main |
| 1.13-E | 3.21/3.16 | 19e6b06c 0x39ff90 | 3d0d49ae 0x239f14 | d8ecb9e9/7d3ffd37 | 893eaca1 | b520ca76 0x290f4 | c1eb08b5 0x7d7585 | main, dspf, fpga |
| 1.20-E | 3.31/3.20 | 999830d9 0x3de2ac | 69921937 0x250d74 | d8ecb9e9/7d3ffd37 | 893eaca1 | 456ae732 0x29064 | 980e2068 0x7d7549 | main, gfx, dspf, fpga |
| 1.21-E | 3.41/3.24 | 89968151 0x3de62c | 69921937 0x250d74 | d8ecb9e9/7d3ffd37 | 893eaca1 | 8c5651c1 0x2907c | fddbc272 0x7d3d6d | main, dspf, fpga |
| 1.23-E | 3.51/3.24 | 3fd0d827 0x3dea2c | 69921937 0x250d74 | d8ecb9e9/7d3ffd37 | 893eaca1 | b9092a87 0x29264 | fddbc272 0x7d3d6d | main, dspf |
| 1.24-E | 3.51/3.25 | f93be573 0x3dea2c | 69921937 0x250d74 | d8ecb9e9/7d3ffd37 | 893eaca1 | b9092a87 0x29264 | f2b319fb 0x7d3db1 | main, fpga |
| 1.30-E | 3.51/3.25 | 695b0822 0x3ed600 | 6e79f39c 0x25a3d4 | d8ecb9e9/7d3ffd37 | 893eaca1 | b9092a87 0x29264 | f2b319fb 0x7d3db1 | main, gfx |
| 1.31-E | 3.51/3.25 | d37cecff 0x3eec24 | 6e79f39c 0x25a3d4 | d8ecb9e9/7d3ffd37 | 893eaca1 | b9092a87 0x29264 | f2b319fb 0x7d3db1 | main |
| 1.50-E | 3.62/3.27 | bee593b6 0x405334 | d1c510cc 0x2675bc | d8ecb9e9/7d3ffd37 | 893eaca1 | eda5944f 0x29e64 | 83fe2f37 0x7d3e09 | main, gfx, dspf, fpga |
| 1.02-J | 2.40/3.04 | dc1d06c8 0x39818c | aaee624c 0x239d14 | (absent) | e9e9336d | 88873ba8 0x290dc | 0bfafea0 0x7cb359 | (first) |
| 1.03-J | 3.03/3.08 | eb418c01 0x39836c | aaee624c 0x239d14 | (absent) | e9e9336d | 18674f85 0x290fc | 776c5003 0x7d62e1 | main, dspf, fpga |
| 1.05-J | 3.03/3.08 | 558d0440 0x399848 | aaee624c 0x239d14 | (absent) | e9e9336d | 18674f85 0x290fc | 776c5003 0x7d62e1 | main |
| 1.06-J | 3.13/3.11 | ff29e7f2 0x399948 | aaee624c 0x239d14 | (absent) | 893eaca1 | 69fa0e5c 0x290fc | e01dfc7b 0x7d62ed | main, dspb, dspf, fpga |
| 1.10-J | 3.13/3.11 | da381464 0x39e9f0 | 3d0d49ae 0x239f14 | (absent) | 893eaca1 | 69fa0e5c 0x290fc | e01dfc7b 0x7d62ed | main, gfx |
| 1.11-J | 3.13/3.11 | 1131e962 0x39ead0 | 3d0d49ae 0x239f14 | (absent) | 893eaca1 | 69fa0e5c 0x290fc | e01dfc7b 0x7d62ed | main |
| 1.13-J | 3.21/3.16 | f5441a06 0x39fe70 | 3d0d49ae 0x239f14 | (absent) | 893eaca1 | b520ca76 0x290f4 | c1eb08b5 0x7d7585 | main, dspf, fpga |
| 1.20-J | 3.31/3.20 | ae631490 0x3de18c | 69921937 0x250d74 | (absent) | 893eaca1 | 456ae732 0x29064 | 980e2068 0x7d7549 | main, gfx, dspf, fpga |
| 1.21-J | 3.41/3.24 | 1b1a37db 0x3de50c | 69921937 0x250d74 | (absent) | 893eaca1 | 8c5651c1 0x2907c | fddbc272 0x7d3d6d | main, dspf, fpga |
| 1.24-J | 3.51/3.25 | 9141f2a4 0x3de8ec | 69921937 0x250d74 | (absent) | 893eaca1 | b9092a87 0x29264 | f2b319fb 0x7d3db1 | main, dspf, fpga |
| 1.30-J | 3.51/3.25 | db37030a 0x3ed4e0 | 6e79f39c 0x25a3d4 | (absent) | 893eaca1 | b9092a87 0x29264 | f2b319fb 0x7d3db1 | main, gfx |
| 1.31-J | 3.51/3.25 | 660b578a 0x3eeb04 | 6e79f39c 0x25a3d4 | (absent) | 893eaca1 | b9092a87 0x29264 | f2b319fb 0x7d3db1 | main |
| 1.32-J | 3.51/3.25 | f9b55cab 0x3eef70 | 6e79f39c 0x25a3d4 | (absent) | 893eaca1 | b9092a87 0x29264 | f2b319fb 0x7d3db1 | main |
| 1.40-J | 3.62/3.27 | 1f758b02 0x3fbe10 | 19e55b08 0x2618fc | (absent) | 893eaca1 | eda5944f 0x29e64 | 83fe2f37 0x7d3e09 | main, gfx, dspf, fpga |
| 1.41-J | 3.62/3.27 | 785ea076 0x3fbe30 | 19e55b08 0x2618fc | (absent) | 893eaca1 | eda5944f 0x29e64 | 83fe2f37 0x7d3e09 | main |
| 1.42-J | 3.62/3.27 | bec7e11f 0x3fc870 | 19e55b08 0x2618fc | (absent) | 893eaca1 | eda5944f 0x29e64 | 83fe2f37 0x7d3e09 | main |
| 1.43-J | 3.62/3.27 | bc39630a 0x3fc870 | 19e55b08 0x2618fc | (absent) | 893eaca1 | eda5944f 0x29e64 | 83fe2f37 0x7d3e09 | main |
| 1.44-J | 3.62/3.27 | 1054f7f2 0x3fc890 | 19e55b08 0x2618fc | (absent) | 893eaca1 | eda5944f 0x29e64 | 83fe2f37 0x7d3e09 | main |
| 1.50-J | 3.62/3.27 | 67cd2d58 0x405214 | d1c510cc 0x2675bc | (absent) | 893eaca1 | eda5944f 0x29e64 | 83fe2f37 0x7d3e09 | main, gfx |

(The "DV-DSP fw" column is the header field build_flash.py calls `sub_cpu`. Gate 24 shows it is the DV DSP.)
## 2. Bootloader verdict

The first 64 KiB of the decoded body (bootstrap 0x0000-0x3fff plus loader 0x4000-0xffff) is
**byte-identical in all 31 official files** (one sha256, 9b44bb7c…, over flash.bin[0:0x10000])
[confirmed]. Icom has never changed it, so there is no function-level diff to report.

The updater writes sector 0 only when it differs. On the emulator, E1.50→E1.50 erased only 0xff0000.
E1.50→v14 (SQ6EMM's loader) erased 0x000000, 42 slot-B sectors, then 0xff0000. v14→E1.50 erased
only 0x000000 and 0xff0000 (slot A already held E1.50) [confirmed: SPIBSC erase logs in
scratch/agents/sdupdate*/]. What follows from that:
- An update between official versions **never rewrites sector 0**. It writes the inactive slot, then
  the marker last, so power loss leaves the loader and the running slot intact.
- SQ6EMM's single-copy sector-0 write happens only when his loader is installed, and again when an
  official file restores the stock loader (any of the 31 does). Ordinary Icom updates do not carry that
  risk. This answers the open question in SQ6EMM-REVIEW.md.
## 3. Changed functions, matched to release notes

### Method

- **Functions.** The main image is ARM code, with a Thumb-2 library block near the end of the code.
  A function starts at an ARM `push {…,lr}` prologue, or at a BL target that at least two call sites
  reach. Single-caller BL targets are dropped because literal-pool words can decode as BL; keeping
  them produced about 60 false "changes" per release. Code ends where the CI-V tables begin. That
  gives 10.4k functions in J1.02 and 11.8k in E1.50.
- **Fingerprint.** SHA-1 over the function's words after masking:
  - ARM B/BL, LDR/VLDR-literal, ADR and MOVW/MOVT immediates
  - Thumb-2 BL/BLX immediates
  - literal words that are image or RAM addresses
  - the embedded "1.xx" version text
- **Matching.**
  1. Pair unique hashes.
  2. Keep the longest order-preserving chain of those pairs as anchors.
  3. Between anchors, pair functions in order when their opcode-sequence similarity is at least 0.55.
  4. Split each changed pair into **trivial** (same size, two or fewer words differ) and
     **substantive** (everything else).
- **Calibration.** E vs J of the same version differs by about 19 substantive functions and 2
  added or removed. That is the noise-plus-region floor [confirmed: 11 E/J pairs, 19–20 each].
  1.42→1.43 and 1.23→1.24 come out at 1 and 0.
### Changes per version step

| Step | Same | Trivial | Subst. | Added | Removed | Release-note items (abridged) | Code evidence |
|---|---|---|---|---|---|---|---|
| J1.02→1.03 | 10342 | 34 | 36 | 1 | 2 | AGC at weak signal; lost RX audio; DV PTT release; M-CH dial reverts to kHz after power cycle; auto-repeater on SUB | key→function converter (E1.50 0x2006cccc) +68 B [inferred: dial/key]; CI-V `0F` and `0F 10-13` handlers changed [confirmed] ↔ SUB-band auto-repeater/duplex [inferred] |
| J1.03→1.05 | 9970 | 267 | 162 | 16 | 14 | Faster boot; callsign display; DR layout; MY CALL not sent | broad change, no single tie |
| 1.05→1.06 (E) | 10385 | 11 | 19 | 1 | 0 | Ref-freq auto-calibration accuracy; DR display; DV RX audio gap on IF-filter change | at the E/J floor; the fixes are mostly in sub CPU (3.03→3.13) and FPGA (3.08→3.11) [confirmed: headers] |
| 1.06→1.10 (E) | 8771 | 1052 | 566 | 65 | 27 | Sync to REF IN; UDP hole punch; Home-CH beep; TWIN PBT icon; SCAN key; old-format settings save; "CI-V commands 25 and 26 work correctly" | key-function table 354→355 [confirmed]; CI-V `14 xx`, `16 5x`, `22 0x`, `27 1x` handlers changed, but the `25` and `26` entry functions are unchanged [confirmed], so that fix sits in a shared callee [inferred] |
| 1.10→1.11 (E) | 10434 | 6 | 10 | 3 | 4 | Hang on multifunction-dial operation | 10 functions, clustered at 0x20037xxx–0x2003axxx [confirmed] |
| 1.11→1.13 (E) | 9878 | 361 | 210 | 23 | 4 | Settings-save prompt in update dialog; ref-freq tuning scale; squelch; TX-history repeater; TX shifted on scope in one band | `1A 08` handler changed [confirmed] |
| 1.13→1.20 (E) | 8688 | 939 | 800 | **918** | 45 | Share Pictures; mic-PTT detect item; DCS/XLX reflectors | largest addition; key table 355→388; new CI-V `1A 0B` [confirmed] |
| 1.20→1.21 (E) | 11232 | 71 | 40 | 3 | 2 | Scan not stopping; standby-beep delay with other makers' DV gear | no CI-V change |
| 1.21→1.23 (E) | 11180 | 82 | 79 | 6 | 5 | Screen redraw after fullscreen; beep 2 s late; DV GW off/on; RTTY DECODE screen | J1.24 is this same code [confirmed: identical step counts] |
| 1.23→1.24 (E) | 11343 | 4 | **0** | 0 | 0 | "Improved transmission quality in the 1.2 GHz band" | main differs in 9 bytes (version text) [confirmed: byte compare]; FPGA 3.24→3.25 |
| 1.24→1.30 (E) | 9254 | 1172 | 843 | 264 | 78 | Scope scroll mode, 4 FIX EDGE, per-band REF; presets; key and mic customisation | key table 388/390→433; new `27 20`; `27 1E` all three slots changed ↔ 4 fixed edges [inferred] |
| 1.30→1.31 (E) | 11055 | 322 | 152 | 25 | 4 | Center-mode REF level during TX; no settings reset | `27 19` (scope REF) handler changed [confirmed] ↔ REF-level fix [inferred] |
| J1.31→1.32 | 11458 | 60 | 35 | 5 | 1 | Satellite tracking step differs MAIN/SUB; forced all-reset (PBT+V/M on DC connect); rare freeze at power-off | CI-V `00` and `05` (frequency) handlers changed [confirmed] ↔ tracking [inferred] |
| J1.32→1.40 | 9329 | 1213 | 915 | 322 | 101 | DV Repeater Monitor; RX route in logs; CI-V 1F 01 with UR only; GW callsign 7th char | new `1A 0C` ↔ repeater monitor [inferred]; `1F 01` set handler changed [confirmed] ↔ note; key table 434 |
| J1.40→1.41 | 11770 | 6 | 3 | 0 | 0 | Satellite QSO playback: TX freq partly missing | the playback-screen function (refs a "00:00:00" time string; E1.50 0x20166d70) +12 B [confirmed diff / inferred tie] |
| J1.41→1.42 | 11746 | 17 | 16 | 0 | 0 | Repeater-monitor TO switch plays the previous repeater's audio | changes in 0x2023xxxx and 0x20011c24 [confirmed]; tie [inferred] |
| J1.42→1.43 | 11774 | 4 | **1** | 0 | 0 | [kHz/M-CH] dead in satellite memory mode | one function (E1.50 **0x20071954**). It indexed a per-band table with band 0 and now uses the MAIN/SUB select bit [confirmed: instruction diff] |
| J1.43→1.44 | 11761 | 9 | 9 | 1 | 0 | Freeze on repeated standby/power-ON; RS-BA1 network delay at standby/power-on | power-sequence function (E1.50 0x2006a0c8) gains a flag check before a LAN-side call [confirmed: diff] |
| J1.44→1.50 | 9933 | 1046 | 742 | 144 | 59 | Repeater-list import; Near-repeater dial; Share Pictures %; DV fast-data beep; SDXC 256 GB; DR set option | new `1A D7` [confirmed] |

E1.31→E1.50 (one step that spans 1.32–1.44) gives 8780 same, 1358 trivial, 1274 substantive, 452 added and
142 removed. Against E1.50, 56% of J1.02 functions are byte-identical after normalisation, rising to 66% at
1.20, 73% at 1.30 and 83% at 1.40 [confirmed].
## 4. Settings (EEPROM) layout per version

The table has five entries of {RAM, shadow, EEPROM, size}. Signature at EEPROM 0x3fcc0
[confirmed: table scan of all 31 mains, settings.py]:

| Versions | Settings signature | Blocks (EEPROM:size) |
|---|---|---|
| J1.02-1.06, E1.05-1.06 | V2.92 | 32d40:8ec 33640:4c6 33b40:e53 349c0:a53 35440:1e16 |
| 1.10-1.13 | V3.62 | 32d40:8ec 33640:4c9 33b40:e53 349c0:a53 35440:1e19 |
| 1.20-1.24 | V3.91 | 32d40:8ec 33640:4ef 33b40:e53 349c0:a53 35440:1e19 |
| 1.30 | V4.62 | 33140:8ec 33a40:4f1 33f40:e56 34dc0:a53 35840:1e19 |
| 1.31-1.32 | V4.72 | 33140:8ec 33a40:4f1 33f40:e56 34dc0:a53 37200:1c89 |
| J1.40-1.44 | V4.92 | 33180:8ec 33a80:4f1 33f80:e57 34e00:a53 37200:1c89 |
| 1.50 | V5.41 | same as 1.40 |

The signature suffix is `-E00` or `-J00`. Every layout change came with a new signature. 1.50 bumped the
signature without changing the layout.

Boot check. Up to 1.30, any mismatch resets; from 1.31, older layouts are converted
[corrected 22 Nov after an emulator test; the first version of this report said every mismatch
resets, which holds only up to 1.30]:
- Up to 1.30: 0x20068014 (E1.50 numbering for the compare) checks the signature at 0x3fcc0 against the
  firmware's own, and any mismatch, older or newer, goes to the all-reset routine. It writes the
  `V0.9P-000` marker, loads defaults and writes the new signature [confirmed on the emulator: 1.24 to 1.30
  reset frequency, display type and language].
- From 1.31: an **up-conversion table** (1.31-E main 0x202db3d4) lists known older signatures (V2.92,
  V3.62, V3.91, V4.62, V4.72; 1.50 adds V4.92). Each entry has a size and converter functions. At boot
  (0x20069888 -> 0x20066824 -> 0x20059d0c) a known older signature is loaded into SDRAM (0x20059d9c),
  converted step by step (0x20059c54; V4.62's converter is 0x200be0c8), copied into the RAM blocks
  (0x20059bc4), and the new signature written (0x2006660c). The all-reset routine (0x20068720 in 1.31)
  runs only for an unknown signature or a failed conversion.
  [confirmed on the emulator, breakpoints in that order: 1.30 to 1.31 kept MAIN 145.680, Display Type B,
  backlight 44% and English; only block 5, whose layout changed, was rewritten, with its old contents
  moved, not defaulted. 1.24 to 1.31 also kept settings, V3.91 to V4.72 in three steps.]
- So: **upgrades** keep settings from 1.31 on, matching Icom's 1.31 note ("no settings reset"); upgrades
  into 1.30 or earlier across a layout change reset. A **downgrade** to an older layout presents a newer,
  unknown signature, which still resets [inferred: the table holds only older ones; not run].
  Moving within one signature (J1.40<->1.44) keeps settings.
- Open: in the emulator's EEPROM files the signature sits 0x180 bytes after the address the code reads
  (half 3 offset 0xfe40 for 0x3fcc0), and the power flags at a different distance (0xfd80 for 0x3fb40).
  Both round-trip, so it is most likely the firmware's own address mapping, but it is not yet explained.
- Calibration: **not identified.** The reset path writes the five blocks plus 0x3a6f0, 0x3fb40.. and
  0x3fcc0..; candidates are EEPROM below 0x32d40 and the second chip. An emulator EEPROM write log of
  an all-reset would settle it.
## 5. CI-V command table

- **Dispatch.** E1.50 0x2000faac: rejects command ≥ 0x29, then indexes 41 × 8-byte entries at 0x202e8e4c.
  Each entry holds a handler base index, the subcommand length, and a pointer to an FD-terminated
  subcommand list.
- **Handlers.** 16-byte entries at 0x202e8f94: flags, then set, read and precheck pointers. This is the same
  design as the IC-7300 [confirmed: disassembly].
- **Table size.** 188 (cmd, sub) entries in J1.02, rising to 192 in E1.50. Nothing was ever removed, and
  E and J have identical sets in every version [confirmed: all 31].

| Version | Added (cmd sub) | Likely feature |
|---|---|---|
| 1.20 | `1A 0B` | 1.20 feature set (Share Pictures / mic-PTT item) [inferred] |
| 1.30 | `27 20` | scope scroll mode [inferred] |
| 1.40 (E: 1.50) | `1A 0C` | DV Repeater Monitor [inferred] |
| 1.50 | `1A D7` | service range, below |

Handlers changed without the table changing: about 30 at 1.10, 74 at 1.20, 105 at 1.30, 72 at 1.40 and 81 at
1.50. Most of these are the shared precheck slot, so they come from refactoring.

**Undocumented commands.** The `1A D0–E7` codes (12 codes present in every version, 13 from 1.50) are the factory
service block already recorded in `UNDOCUMENTED_CIV.md`. That block is unchanged across releases apart from
the 1.50 addition. Icom's CI-V reference guide is not on this host (the `fw/*.txt` manuals do not contain
the command table), so I have not checked each public code against it [not verified].
## 6. what stays put

- **Startup code never moves.** Only startup code below about 0x20007d3c (J) or 0x20008ec0 (E) has the same
  address as in E1.50, which is about 0.6% of functions. Everything else drifts by these amounts
  (E1.50 minus the version):

  | Version | Drift near 0x20020000 | Drift near 0x20100000 | Drift near 0x20200000 |
  |---|---|---|---|
  | J1.02 | +0x6f0 | +0x22298 | +0x4dcf8 |
  | 1.20 | | +0x12adc | |
  | 1.30 | | +0x82f4 | |
  | 1.40 | | +0x35d8 | |

- **E vs J.** J sits **+0x10** from E for the same version beyond about 0x20010000, and differs by up to
  0x58 inside the region code [confirmed: 1.50-J vs 1.50-E, 99.8% identical].
- **Zero-move steps.** 1.23→1.24 (E), 1.40→1.41 and 1.42→1.43 move nothing [confirmed].
- **Hook sites are matchable.** Of the TRV-1.6c patch set (1093 ops), 63 fall in code. In J1.02, 4 of those
  63 sit in byte-identical functions; in 1.40–1.44, 26 do; in J1.50, 62 do. None keeps its E1.50 address
  in any other build. A patcher has to re-resolve every site per build, but can do it by function
  fingerprint plus offset.

Anchor addresses, mapped from E1.50 through the function matches. Both ICAP BL sites were verified to call
the matching callee in all 30 other builds.

| Ver | ICAP recorder BL (hook 8) | LAN TX fetch BL | RX DMA ISR | version check | key→func | CI-V dispatch | CI-V table | key-func table (n) |
|---|---|---|---|---|---|---|---|---|
| J1.02 | 0x200d318c | 0x200c5f48 | 0x200c5988 | 0x20065b40 | 0x20068d00 | 0x2000f8e8 | 0x20288a98 | 0x2028ee70 (354) |
| E1.05 | 0x200d3568 | 0x200c62e8 | 0x200c5d28 | 0x20065d0c | 0x20068e84 | 0x2000f89c | 0x2028a010 | 0x202903e8 (354) |
| E1.10 | 0x200d71b8 | 0x200c9f08 | 0x200c9948 | 0x200662c4 | 0x20069464 | 0x2000f8ec | 0x2028eb34 | 0x20294f3c (355) |
| E1.13 | 0x200d7fbc | 0x200cad0c | 0x200ca74c | 0x20066410 | 0x200695f0 | 0x2000f8f0 | 0x2028fb7c | 0x20295fd4 (355) |
| E1.20 | 0x200e2908 | 0x200d554c | 0x200d4f8c | 0x200671b8 | 0x2006a444 | 0x2000f8f0 | 0x202c7a44 | 0x202cdf18 (388) |
| E1.23/1.24 | 0x200e2cf8 | 0x200d590c | 0x200d534c | 0x200672bc | 0x2006a548 | 0x2000f8f0 | 0x202c811c | 0x202ce5f0 (390) |
| E1.30 | 0x200ed0c8 | 0x200dfa30 | 0x200df470 | 0x20067b80 | 0x2006ae48 | 0x2000f9e4 | 0x202d4084 | 0x202da5e8 (433) |
| E1.31 | 0x200ee3e4 | 0x200e0d48 | 0x200e0788 | 0x20067f38 | 0x2006b2b0 | 0x2000f9e4 | 0x202d53e4 | 0x202db9e8 (433) |
| J1.32 | 0x200ee83c | 0x200e0dc4 | 0x200e0804 | 0x20067f78 | 0x2006b300 | 0x2000fa50 | 0x202d5854 | 0x202dbe58 (433) |
| J1.40/1.41 | 0x200f1d50 | 0x200e4134 | 0x200e3b74 | 0x200685e0 | 0x2006b9d8 | 0x2000fb04 | 0x202e10b8/c8 | 0x202e783c/4c (434) |
| J1.42/1.43 | 0x200f1d88 | 0x200e416c | 0x200e3bac | 0x20068608 | 0x2006ba00 | 0x2000fb04 | 0x202e1110 | 0x202e8294 (434) |
| J1.44 | 0x200f1d94 | 0x200e4178 | 0x200e3bb8 | 0x20068608 | 0x2006ba0c | 0x2000fb04 | 0x202e1138 | 0x202e82bc (434) |
| E1.50 | 0x200f5328 | 0x200e76d0 | 0x200e7110 | 0x200698a8 | 0x2006cccc | 0x2000faac | 0x202e8e4c | 0x202f009c (434) |
| J1.50 | 0x200f5338 | 0x200e76e0 | 0x200e7120 | 0x200698b8 | 0x2006ccdc | 0x2000fb04 | 0x202e8e5c | 0x202f00ac (434) |

The other J builds sit at E+0x10, except in the region-specific code (CI-V dispatch). The full 31-row table
is in `anchors.txt` and `datatabs.json`.
## 7. fixes that reveal hardware or timing quirks

- **1.2 GHz TX quality (E1.24) was an FPGA-only fix.** Main code is unchanged (9 bytes, version text only)
  [confirmed] and the FPGA went from 3.24 to 3.25. The J page for the same build says only "change due to
  overseas-production circumstances". That points to a production part change on the 1.2 GHz path that the
  FPGA compensates for [inferred].
- **The reference oscillator needed three passes.** 1.06 improved auto-calibration accuracy, 1.10 added
  Sync to REF IN, and 1.13 refined the tuning scale. Each came with a sub-CPU/FPGA bump. An emulator should
  expect REF-adjust state to be firmware-version-specific [inferred].
- **DSP reconfiguration glitches.** 1.06 removed an RX audio gap on IF-filter change in DV. J1.03 fixed RX
  audio that could disappear and improved weak-signal AGC.
- **DV end-of-over timing.** 1.21 and 1.23 fixed standby-beep timing: a beep that was late with non-Icom DV
  equipment, and a beep about 2 s late after a bare repeater kerchunk. That means the end-of-transmission
  detection depends on how the far end terminates the stream.
- **Power sequencing.** 1.32 added a forced all-reset at DC connect and fixed a rare freeze at power-off.
  1.44 fixed a freeze on repeated standby/ON and an RS-BA1 network stall. In code, 1.44 gates a LAN-side
  call in the power sequence on a status flag [confirmed: diff; inferred meaning]. Fast standby cycling with
  the LAN up is a race worth reproducing in the emulator.
- **MAIN/SUB asymmetry bugs.** 1.03 (auto-repeater on SUB, scope max-hold across bands), 1.32 (satellite
  tracking step) and 1.43, where the satellite memory lookup was hard-wired to band 0 [confirmed]. Code paths
  per band are easy to get wrong, so emulator tests should exercise SUB.
- **Scope offsets.** 1.13 fixed a TX signal drawn shifted in one band, and 1.31 fixed the REF level during
  TX in Center mode. Scope rendering depends on band-specific LO/offset handling [inferred].
## 8. Update and integrity checks

The updater's check (E1.50 0x2005e8c0) and verify (0x2005ef20) functions are **semantically identical in
all 31 mains**. Their compares, seeks, error codes and calls match; only struct offsets and literal pools
move [confirmed: updsem.py]. **No version added or tightened verification.** The checks are:
1. Magic `33 99 11 33`, and model `39 13` in the last two bytes.
2. Each unit version in the header is compared with what is installed. The results become per-unit
   "needs update" flags (front, sub CPU, DV DSP, FPGA). The sub-CPU field is skipped when
   0x2005d7a4 says so for the radio (the J case, inferred).
3. Descrambling: KEY fixed (counter starts at 0xd = 0x38−0x2b). The **initial feedback byte of
   each domain is the byte-sum of a version string**: main = trailer main version, aux1+2 = the
   sub-CPU ("region") string, aux3 = the FPGA version [confirmed: matches the recovered IV in all 31
   files; code at 0x2005eb4c/0x2005ecac/0x2005ed38]. This closes the "IV-selection rule unknown"
   gap in SQ6EMM's docs.
4. **Destination lock:** the first 0x80 bytes of the new main image are decompressed, and the 16-byte
   code at image +0x40 (one value for every E file, another for every J file) must equal the running
   image's code or a fixed "universal" code. A running image that carries the universal code accepts
   any file (0x2002622c) [inferred from disassembly, not run]. So E↔J cross-flashing is refused.
5. Plain MD5 per domain: main always, aux1+2 only if the sub CPU is flagged, aux3 only if the
   DV DSP or FPGA is flagged.
6. None of the following, in any version: a signature, a CRC over the image, a check of the trailer's
   main version (it is only summed), or downgrade/rollback protection [inferred from disassembly].
   Any official file of the same region installs over any other.
