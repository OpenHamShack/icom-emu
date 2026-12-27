# CPU ↔ DSP link protocol, from the DSP side (TMS320C6745, v1.42 "DSP Program" 3.11)

Started 2026-09-24. Source: `scratch/unpacked/142/front_cpu.bin` (file name is historical: it is
the **DSP Program**, see [[multi-cpu-images]]). Everything below is read from the DSP's own code
unless marked otherwise. CPU-side counterparts: `hw/rza1/scif.c`, [[multi-cpu-images-history]]
("SCIF5 command API").

## Tooling (all in `tools/dsp/`)

| Tool | What it does |
|---|---|
| `ais2elf.py` | parses the AIS boot script, writes an ELF with one section per Section Load at its real address + a `.c6xabi.attributes` (Tag_ISA=C674x) so `dis6x` decodes FP and compact opcodes |
| `c6x_consts.py` | recovers 32-bit constants from MVK/MVKL+MVKH pairs in `dis6x` output |
| `c6x_xref.py` | call graph / function owner / DP-relative (`*+B14[n]`, scaled by access size) xrefs; extra function starts from `<dis>.starts` |
| `cinit.py` | walks the `.cinit` table (initialised globals, incl. the command dispatch table) |

Recipe:
```
python3 tools/dsp/ais2elf.py scratch/unpacked/142/front_cpu.bin scratch/dsp/dspprog.elf
~/.local/ti-cgt-c6000/ti-cgt-c6000_8.3.1/bin/dis6x scratch/dsp/dspprog.elf scratch/dsp/dspprog.dis
```
**Why the old "~30 % undefined words" figure was wrong:** earlier disassembly ran on the raw file.
Section 0's data starts at file offset 0x28, so the 32-byte fetch packets were misaligned and the
C674x compact-instruction headers (`.fphead`) were misread. Disassembled at the real addresses,
`.word` lines drop to about 5 %, and those are mostly the data sections. The linear disassembly
plus these scripts is enough for protocol work; no CFG or decompiler was needed.

## Image layout (AIS)

`0x58535963` (Sequential Read Enable, per TI SPRAB04/SPRAAT2), `FunctionExec idx=5 (0x0e000204,
0x60239, 5)` (a ROM clock/PLL-style config; index meaning not confirmed), then 7 Section Loads, all
in L2 RAM, then `Jump&Close 0x118177a0`.

| Load addr | Size | Contents |
|---|---|---|
| 0x11800000 | 0x17b20 | `.text` |
| 0x1181ee30 | 0x64c8 | constants (incl. version strings at 0x11825280 / 0x118252c0) |
| 0x1182f2f8 | 0x281c | `.cinit` |
| 0x11832158… | small | vectors / misc |

`_c_int00` = 0x118177a0: SP = 0x1181f2f4, **DP (B14) = 0x11831b18**, then calls 0x11816f60, the
auto-init at 0x118179a0 (cinit table 0x1181f2f8), and 0x11817120 (main). `.bss`/`.far` live at
0x11817b20–0x1181ee30 and 0x11831b18+. DSP Data (`dsp_program.bin`) isn't in the AIS script; the
DSP reads it from its flash at runtime (its version tag lands in RAM at 0x1181ec58).

Peripheral base pointers are globals initialised by `.cinit`, not inline constants. That's why a
constant scan of the code finds none. DP-relative ones: DP+0x5e0 EDMA3CC 0x01C00000, DP+0x5e4
McASP0 0x01D00000, **DP+0x5e8 McASP1 0x01D04000**, DP+0x5ec McASP2, DP+0x5f0 SPI0 0x01C41000 (its boot flash), DP+0x5f4 SPI1 0x01E12000 (probably the FPGA),
DP+0x604/0x608 McASP0 DATA 0x01D02000, DP+0x60c/0x610 McASP1 DATA 0x01D06000.

## Physical link

The CPU's SCIF5 pins go to **McASP1** on the DSP (DSPCK→ACLKX1, DSPR→AXR1[2], DSPX→AXR1[1]; pin
table in [[ic7300-signal-chain]]). The DSP **receives on serializer 2 (RBUF2, McASP1+0x288)**.
It **transmits via EDMA**: `0x11814ae8` is called from the EDMA setup at 0x11814664 with src =
0x1183213c (the "TX word" global, DP+0x624), dst = McASP1 DATA, channel 3. The code never reads
the TX word; only the EDMA does. McASP transmits MSB-first and the CPU bit-reverses in software,
so both ends see the same 32-bit word value (e.g. the DSP sees `0xE0000000` as `0xE0000000`).

**Every word slot carries one word in each direction.** The DSP always sends *something*: the ISR
picks the next TX word on every frame (see below). So a CPU "reply" is simply the next DSP word
whose class nibble it is waiting for.

## McASP1 ISR (0x11811e78–0x1181231c, the only `B IRP` function)

- **RX** (RSTAT bit 5 RDATA): `w = RBUF2`, saved to DP+0x620 (0x11832138).
  - `w>>24 == 0x43` is handled **inline**: the previous P[0x43] goes to 0x11818538 and `w` is stored
    in P[0x43] (0x11817b58). Then floats: 0x11817da8 = (byte1 ? 0.0625 : 0), 0x11817dac = −1.0,
    and `f(10·byte2, 8000.0)` → 0x11817da0, with a ±0.1 constant chosen by the result's magnitude.
    This looks like a fast-path tone/frequency parameter (not yet named).
  - `w>>24 == 0x48` sets byte flag `*(DP[0x61c]+0x30) = 1`, then falls through.
  - every non-0x43 word is pushed into the **RX ring** at 0x11819300: {buf*, size, wr_count,
    rd_count, widx…, overflow flags at +0x18/+0x19}. A 0xDEADDEAD sentinel is written after the
    newest entry. The main loop drains it through the dispatch table.
- **TX** (otherwise; XSTAT bit 6 is written to clear it): choose the TX word from 7 slots
  `C[k]`, each a pair (word, stamp) at 0x11817ba8 + 8k, against "last sent" copies
  `L[k]` at 0x11818588 + 8k:
  1. `C0 != L0` (both words compared) → send C0.word
  2. `C3.stamp != L3.stamp` → send C3.word (slot 3 = 0x11817bc0, class 7)
  3. `C6.stamp != L6.stamp` → send C6.word (identity reply)
  4. otherwise, round-robin fallback:
     - byte DP+0x1eb == 0 (the flash-update mode flag, cleared by E2) → send **C5** (0xE… page verify)
     - else if the word at 0x118185d0 ("L[18]") != 0 → send **C4** (class 8); cleared when it is 8.
       It is not a counter but the state of the total-gain measurement ("Gaps closed" below)
     - else bit 23 of P[0x00] (0x11817b20) clear → **C1** (class 1), set → **C2** (class 2)

### TX slots (initialised by 0x118131f8)

| Slot | Addr (word) | Initial word | Class | What it carries |
|---|---|---|---|---|
| C0 | 0x11817ba8 | 0x00000000 | 0 | top priority (sent whenever anything in it changes). byte1 = 7-bit slewed magnitude + bit7 "still moving" (same idiom at ≥4 sites, incl. the 0x00 handler's neighbours and 0x1180d638/0x1180fdd8); byte0 bit6 = \|x\| < ~1.5e-6 test (0x1180fa60); a flag bit in byte3's low nibble. **byte0 bit 5 = VOX trip, bit 4 = anti-VOX trip** (0x11800148-0x1180020c; READ, CPU side EMULATOR, see "Gaps closed"). A live meter-like value (medium) |
| C1 | 0x11817bb0 | 0x10000000 | 1 (9) | byte0 = int·2.2 (0x11803968, 0x118071cc, 0x11807488, 0x118076a8) or two 0..1 floats ·255 → byte0/byte1 (0x11802afc, in 0x11801108); byte3 bits 26/27 = 2-bit status (≈12 sites in the 0x22 mode code); **bit31** set from the audio-block code at 0x118125b0 (flag \| DP+616), turning class 1 into **9**, which the CPU aliases to class 1 ✔. It is the FPGA's **ADC overflow** flag: CPU 0x203df1ce → 0x20390314 → CI-V 15 07 and the red OVF on screen (READ + EMULATOR, "Gaps closed"). CPU: "step towards target using byte 2" (medium-high for "meter reading") |
| C2 | 0x11817bb8 | 0x20000000 | 2 | byte2 = a value saturated to 0..255 (0x11802204, same pass as C1 in 0x11801108). Not just an ack: C1 or C2 goes out by P[0x00] bit 23 (medium) |
| C3 | 0x11817bc0 | 0x70000000 | 7 | CW tone offset for AUTO TUNE: written at 0x1180ddac-0x1180ddfa (in 0x1180d9cc), CW/CW-R only; bits 9..0 signed offset in Hz (±511), bit 15 level flag (READ; "Gaps closed") |
| C4 | 0x11817bc8 | 0x80000000 | 8 | byte0 = computed byte (0x11803cd4, in 0x11803b08); byte1 bits 1..0 = stage field (set to 2 at 0x11803bb4/dcc, 0x11804028/210, cleared at 0x1180416c, bit0 set by 0x11804e18/0x11805008). Sent while the measurement state at 0x118185d0 ("L[18]") ≠ 0, which the ISR clears at 8; set by the 0x6b handler (1 start, 8 stop) and 0x11803b08 (7, 8). The total-gain adjustment's result (READ; "Gaps closed") |
| C5 | 0x11817bd0 | 0xE0000000 | E | firmware page verify: page counter + −checksum (B0–BF handler) |
| C6 | 0x11817bd8 | 0xF0000000 | F | identity reply (E0 handler), stamp at 0x11817bdc |

Slot words are little-endian in DSP RAM (byte N = address + N). C0–C4 are written from the
audio/mode code, never from command handlers, so they are DSP → CPU telemetry. The writer list
comes from a Sonnet subagent; attribution to functions is approximate because `c6x_xref.py`
function boundaries over-merge.

The handlers rewrite only the low bits of each slot, so the class nibble is fixed per slot.

## Command dispatch

The main loop (0x11812668, never returns) alternates between audio-block work (gated on EDMA3CC
IPR bits 1/2, then a call to 0x11812324) and draining the RX ring, calling `table[w>>24](w)` for
each word (0x11812644 is the one-shot dispatch helper). Opcodes **0x20/0x21 and 0x25 are
coalesced**: the loop only parks them in DP+0x26c / DP+0x274, so only the newest one is applied,
at a fixed point in the loop. The table has 256 entries, initialised by `.cinit` to RAM 0x11818100. Default handler 0x1180a008 is just `return`, so unknown
opcodes are silently ignored.
Almost every handler starts with `prev[op] = P[op]; P[op] = w;`: P = "current word per opcode"
at 0x11817b20…, prev = P + 0x9e0. Initial P values are the bare opcode (`0xNN000000`), except
0x20/0x21 = 0xFFFFFFFF, 0x22 = 0x22FFFFFF, 0x40 = 0x40005555.

Per-opcode semantics were read by subagents (Sonnet) from the disassembly. Mechanics are
address-verified; the "meaning" column is inference unless marked. Rows marked ✔ I re-checked
myself. P slots are 0x11817b20 + 4·k in table order, not 4·opcode.

| Opcode | Handler | P slot | Decode → effect | Meaning (confidence) |
|---|---|---|---|---|
| 0x00 | 0x1180a030 | b20 | bit9: one-shot trigger (DP+0 byte = 1, bit cleared back in P); bit5: DP+1 halfword = 0x30; bits13/12 → 2-bit code, on change `0x11806cac` (full reset / partial reset / idle, which installs callback 0x11804350 at DP+187); **bit23 selects TX fallback C1 vs C2** ✔ | mode/reset control word (low) |
| 0x01 | 0x1180a00c | b24 | store only; bit2 is read by 0x1180de18 (±1.0 direction from 0.3-scaled compares vs DP+118) | slew enable/direction (low) |
| 0x10 | 0x11809fb8 | b28 raw, **b2c freq** | bit23=0: bits 10..0 → freq bits 26..16; bit23=1: low 16 bits → freq low half ✔ (0x100000D7 + 0x1080B2C0 → 0xD7B2C0 = 14 136 000) | RX frequency incl. 36 kHz IF (high). No static reader of b2c in the DSP Program |
| 0x20 | 0x11809f40 → 0x11808bb0 | b30 | change-gated; two 9-bit fields (bits 17..9, 8..0), difference bounded 180/−140, bit9 sign; trig polynomial + table MAC → DP+142/145/146/148; resets P[0x21] | filter coefficient generator, PBT/notch-like (medium) |
| 0x21 | 0x11808ac4 → 0x11807ea0 | b34 | 6-bit preset index (bits 5..0, ranges <10/<24/<30), 12-bit signed field bits 23..12; copies 11-float presets from 0x11825290; resets P[0x20] | filter-shape preset, pairs with 0x20 (medium) |
| 0x22 | 0x11807378 | b38 | gated on byte1 change; byte1 indexes a jump table at 0x11832270 (about 17 valid) that installs per-mode callbacks (DP+51/121/187), resets state, 480-sample (10 ms at 48 kHz) settle counter, clears C1 low bytes | **operating mode / demodulator select** (high for role) |
| 0x23 | 0x11806b48 → 0x11806a30 | b3c | byte1 → (255−b)/256 → DP+48/50, ×0.65 → DP+10; nibble → 16-entry double table 0x11824088; helper 0x11806a30 also called from the 0x22 mode branches (≥14 sites) | shared gain/reference context (low) |
| 0x24 | 0x11806918 | b40 | byte0 → 3.0 + (255−b)·4/255 (3.0..7.0) → DP+161; byte1 → tables 0x11819468/0x11819868; nibble bits 19..16 → table 0x11824d30 | 3–7 range suggests kHz, e.g. a filter width (medium-low) |
| 0x25 | 0x118067e8 → 0x11806004 | b44 | coalesced; bit23 sign, bits 9..0 magnitude clamped 1020, bits 17..16 select 48- or 60-long coefficient sets, SPLOOP FIR/biquad regeneration | IF filter width/shape (medium) |
| 0x27 | 0x11805fd8 | b48 | store only | CPU side (READ, 0x200b1f20): byte 1 total-gain calibration, byte 0 per-band-group cal; see "The CPU's parameter table" |
| 0x40 | 0x11805fb0 | b4c | store only (initial 0x40005555) | ? |
| 0x41 | 0x11805f40 | b50 | bits 19..16 index a 16-float geometric table 0x11824580 (0.0058→0.647) → DP+120 | smoothing/decay rate, AGC-like (medium) |
| 0x42 | 0x11805ee4 | b54 | byte1, byte2 /255 → 0x11817db8/dbc | two levels (low) |
| 0x43 | 0x11805e00 (+ ISR fast path) | b58 | byte1≠0 → 0.0625; byte2 → 10·b/8000 → da0 with ±0.1 slew | tone generator, e.g. CW sidetone? (medium-low) |
| 0x44 | 0x11805d40 | b5c | ignores own payload, re-derives P[0x42] → dc0/dc4 | commit of 0x42 (medium) |
| 0x48 | 0x11805c2c | b60 | bits 21..8 == 0 → zero the struct at DP+0x61c (the one the ISR flags); byte0 /255 → dc8; bits 23..22 mode → 0x11805b2c | effect block reset/level (low) |
| 0x49 / 0x4a | 0x1180592c / 0x11805750 | b64 / b68 | identical: byte1, byte2 through a 3-segment log taper → DP+344..348; 0xFF = off flags DP+1388/1389 | two log-taper levels, e.g. AF/RF gain? (low) |
| 0x4b, 0x4d, 0x4e, 0x4f | — | b6c, b74, b78, b7c | store only (0x4d's neighbour code re-reads P[0x4c]); 0x4e is read by the AUTO TUNE code (pitch, 0x1180d9cc); no reader of 0x4b anywhere, so dead on the DSP side (READ) | CPU sources known (READ; 0x4d and 0x4f also EMULATOR): 0x4b a TX-only byte, 0x4d monitor level in TX, 0x4e (CW pitch − 300)/5, 0x4f RX HPF/LPF; see "The CPU's parameter table" |
| 0x4c | 0x118055e0 | b70 | nibble → one of about 9 float constants → DP+179/180 | discrete time-constant preset (low) |
| 0x61 | 0x11805360 | b80 | byte2 clamped 0..51 → 52-float table 0x11823638 → DP+269 (×6000 = 67.0 … 254.1 Hz and 1750 Hz: the CTCSS tones, 150.0 included, and the tone burst); bits 8..0 → a Golay (23,12) code word, polynomial 0xC75 (SPLOOP at 0x118053f0), inverted when bit 9 is set → DP+1044 | **tone squelch / tone encoder: CTCSS tone index (byte 2), DCS code (bits 8..0) and polarity (bit 9)** (READ; DCS reading INFERRED from the polynomial) |
| 0x62 | 0x11805178 | b84 | nibble → 2-bit category + tables 0x11824e48 → 0x1181b0b8; nothing else reads P[0x62] | shape selector (low). The CPU only ever sends the bare 0x62000000 (READ, EMULATOR), so category 0 always; purpose OPEN |
| 0x6b | 0x11804e68 | b88 | bit 1 set: save P[0x00] bit 7, P[0x27] byte 1, DP+204; force P[0x27] byte 1 = 0x80, set P[0x00] bits 7..8, state 0x118185d0 = 1, target from bits 7..2; bit 1 clear: restore, state = 8. State machine 0x11803b08 measures smoothed power (DP+232) into C4 | **Total Gain adjustment** (READ; "Gaps closed") |
| 0x80, 0x81 | 0x11804d30, 0x11804d08 | b8c, b90 | store only; nothing reads P+0x6c / P+0x70, and the CPU never sends either (READ) | dead in DSP 3.11 / CPU 1.42 |
| 0xA0–0xAF | 0x11804cd4 → 0x11804bf0 | ba0 | `buf[byte1] = byte0` (buffer 0x118185e8); byte1 = 0xFF commits the 256-byte page to flash **0x28000 + (bits 26..16)·256** ✔; bit27 = last | byte-wise writes to the 0x28000–0x4FFFF store (high) |
| 0xB0–0xBF | 0x11804bc4 → 0x118049e8 | ba4 | firmware page data, 3 bytes/word, running checksum into C5 | firmware update data (high) |
| 0xE0 | 0x11804728 | b94 | identity query, see below ✔ | (high) |
| 0xE1 | 0x118046f4 | b98 | erases 32 KB blocks 5..9 = 0x28000–0x4FFFF ✔ | erase the A0 store (high) |
| 0xE2 | 0x11804624 | b9c | sets page address, sets up C5, clears DP+0x1eb | begin firmware write (medium-high) |
| 0xE3 | 0x118044e4 → 0x11804430 | — | ignores payload; flushes a pending page, sets DP+0x1eb = 0xFF (back to normal TX rotation) | end write session (high) |

No handler in 0x00–0xE3 writes TX slots C0–C4. Only 0x22's mode branches touch C1 (clearing it),
and the flash family writes C5/C6.

### Identity (0xE0)

`w & 1` selects the half (0 = first 3 digits, 1 = last 4) and `(w >> 1) & 3` selects the record. The
reply goes into C6 bytes 2,1,0 = three ASCII characters, and the low nibble of byte 3 = hex value of
the 4th character, class 0xF. Then the stamp is incremented.

| CPU cmd | Record | Source | v1.42 reply |
|---|---|---|---|
| E0000000 | 0 DSP Program | compiled-in "3110" | **0xF0333131** ("311") |
| E0000001 | 0 | compiled-in "1070" | **0xF0313037** ("107") |
| E0000002 | 1 FPGA | read at runtime: if the 8-byte tag at 0x1181ec60 == "31501120", the constants "3150"/"1120"; else 7 BCD digits from 0x1181ec68 | "3.16" per CPU check; odd half unknown |
| E0000003 | 1 | as above | ? |
| E0000004 | 2 DSP Data | runtime tag at 0x1181ec58 (= last 8 bytes of DSP Data = "20001000") | **0xF0323030** ("200") |
| E0000005 | 2 | | **0xF0313030** ("100") |

The emulator mock (`scif5_dsp_identity_reply`) had cmd1/cmd3/cmd5 as guesses copied from the even
half. cmd1 and cmd5 are now known from the images. cmd3 depends on what the FPGA reports.

## DSP flash map and what "DSP Data" is (2026-09-24)

The DSP Program's SPI0 flash code has six users of the command buffer at 0x1181eb50 (found by
constant recovery). They are: read 0x03 (0x11815540), page program 0x02 (0x118156e4), 4 KB / 32 KB / 64 KB erases
0x20/0x52/0xD8 (0x1181580c / 0x11815964 / 0x11815874), and the FPGA configuration stream
(0x11815df4). The read routine is called **only** for two 8-byte version tags.

| Flash range | Contents | Evidence |
|---|---|---|
| 0x000000–0x027F08 | DSP Program (AIS, booted by the ROM) | size 0x27F08, tag "31101070" at its end |
| 0x028000–0x04FFFF | CPU-writable store: 0xE1 erases it, 0xA0–0xAF write pages, 0xE3 closes. **Unused in practice**: no CPU release sends A0–AF or E1 and the DSP never reads it (see below) | E1 loop; A0 page address 0x28000 + n·256 |
| 0x050000–0x0FFF08 | DSP Data (inferred: its size 0xAFF08 ends exactly at the tag) | tag read at 0xFFF00 → 0x1181ec58 |
| 0x100000– | FPGA: 8-byte tag, then the bitstream, which the DSP streams to the FPGA at boot | 0x11816080 (tag), 0x11815df4 (stream from 0x100008) |

**Nothing uses the 0x28000 store (2026-12-27).** The DSP side can erase it (E1) and write it a
byte at a time (A0–AF), but nothing on either side reads it, and the CPU never writes it:

- *Read*: the DSP Program's flash read routine has two callers, both for the version tags above.
- *Read*: in every CPU release from 1.11 to 1.43, the only words built for the link with a high
  byte at or above 0xA0 are B0 (0x200b2fc8), E2 (0x200b3040) and E3 (0x200b304c), all on the
  firmware-update path (0x20025044/0x20025288). No A0–AF or E1 constant is passed to the queue
  0x200b10a0 or the direct sender 0x200b2440. A computed opcode was not ruled out statically,
  which is why the emulator check below matters.
- *Emulator* (`machines/ic7300/tools/dac_civ_trace.py`, v1.42): with RZA1H_DEBUG=dsp logging every
  changed command word through boot, band, dial, mode, PTT, RF POWER, REF Adjust and ADJUST MODE
  with its menus, no A0–AF or E1 word appears.

*Inferred*: a store left from development or for a service tool that talks to the DSP directly;
the factory adjustments the CPU makes are kept in the EEPROM's block at 0x3ec0, not here.
*Open*: its contents on a real board have not been read (a dump of the DSP flash would show
whether it is blank, 0xFF, or holds something written at the factory by other means).

**DSP Data is not executed or bulk-read by the DSP Program.** Only its version tag is read, for the
0xE0 identity reply. Its contents: a 776-entry (offset, length) directory (0x1840 bytes), then
blobs of about 1.5–2.5 KB with about 7.0 bits/byte entropy, i.e. compressed data. The earlier
"genuine C674x code" reading ([[multi-cpu-images-history]]) came from misaligned raw disassembly
and should be treated as wrong. What reads it is open. Candidates: code reached only through
pointers (not seen by the constant scan), or nothing in v1.42 at all.

**FPGA image (`dsp_data.bin`):** its first 8 bytes are the tag **"31601130"**, the 8 bytes the DSP reads from
flash 0x100000. The version is "3.16"/"1130", so identity cmd3 is *probably* 0xF0313133 ("113"+'0').
That assumes the BCD digits at 0x1181ec68 match the tag, which isn't verified; the special case
compares against "31501120", i.e. FPGA 3.15. The bitstream starts at +0x28 and ends at 0xd1cc9
(about 859 KB). An uncompressed EP4CE55 bitstream is roughly 1.8 MB (from memory, check the
Cyclone IV handbook), and the entropy is about 6.6 bits/byte in the dense middle, so the image is
probably Quartus-**compressed**.

## Emulator model (`machines/ic7300/hw/fake_dsp.c`, 2026-09-24)

scif.c passes every complete SCIF5 word to `fake_dsp_command()`. Each CPU one-word read (an arm
of `scif5_arm_retry_timer`) asks `fake_dsp_next_word()` for one frame. The model keeps P[] and the
C0..C6 / L slots, and picks the word with the ISR's priority. Its 0xE0 identity replies come from
the three version tags.

**Link timing learned while building it (CPU side, confirmed):**
- `scif5_arm_retry_timer` is "receive one word": a line turnaround via the P8_2/P8_11 pin mux, then a
  one-word read. Each arm is one DSP frame.
- `dsp_identity_query_cmd0..5` transmit the query, **discard 2 reads**, then accept class F
  within 18 more. So the DSP must answer no earlier than the 3rd frame after the command. The
  model applies commands 2 frames after arrival (`FAKE_DSP_CMD_LATENCY_FRAMES`). An eager model,
  or one with a 1-frame lag, answers inside the discarded reads and brings up "DSP is not
  working correctly".
- `scif5_classify_reply` stores **every** received word in a 16-entry per-class table at
  **0x20414C48**. `FUN_200b4f4c` unpacks it into the state struct at **0x203DF100**:
  - class 1: bits 25..16 → +0xcc, bit 31 → +0xce, low 16 bits → +0xd0 (gated)
  - class 7: bit 15 → +0xf5, signed low 10 bits → +0xf6
  - class 0: bits 15, 8, 5 and 4 → flags at −0x1a5/+0x105/−0x1ac/−0x1ab
  - class 2: byte 2 → +0x9e
- Traffic in a 150 s boot: ~2000 frames, but only **42 command words** (25 opcodes, sent on change
  only). Opcodes seen: 00 01 10 20 21 22 23 24 25 27 40 41 42 43 44 49 4a 4b 4c 4d 4e 4f 61 62 e0.
  Never seen at boot: 48, 6b, 80, 81 (and the flash family).

**Experiment knobs:** `RZA1H_DSP_SLOT="k=0xWORD,..."` plants slot values, and
`RZA1H_DSP_SWEEP="k:lo:width"` ramps a field. Planting C0, C1 or C3 values (byte-wide fields)
changed nothing on the main screen. The S/Po bar isn't driven by those fields as planted. C4
(class 8, never sent: the L[18] setter is unknown) and the SSIF stream are the remaining
candidates.

## McASP pin directions and audio format (DSP init 0x11813d24, 2026-09-24)

Read directly from the SRCTLn writes: SRMOD 1 = TX, 2 = RX, with DISMOD = 3 on all.
PDIR = 0x55, so AXR0[0], [2], [4] and [6] are outputs, and PFUNC = 0 (all pins are McASP).

| McASP0 pin | Dir | Net ([[ic7300-signal-chain]]) |
|---|---|---|
| AXR0[0] | TX | ? — likely DFX_DET or DFX_AGC → FPGA (user's schematic reading: FPGA → FPX_DET → IC991 PCM1754 speaker DAC, FPX_AGC → IC971 AGC DAC) |
| AXR0[1] | — | unused |
| AXR0[2] | TX | ? — the other of DFX_DET / DFX_AGC |
| AXR0[3] | RX | ? — probably from the FPGA (IF samples?) |
| AXR0[4] | TX | DX_REC → CPU SSIRxD0 |
| AXR0[5] | RX | DR_AF ← CPU SSITxD0 |
| AXR0[6] | TX | DX_FMT → CPU SSIRxD1 |
| AXR0[7] | RX | DR_RSV ← CPU SSITxD1 |

The CPU-facing directions match the net names (DX = DSP transmits, DR = DSP receives).

Format: XFMT/RFMT 0x180f0 = 32-bit slots, MSB first, 1-bit data delay. AFSX/RCTL 0x111 = 2-slot
(I2S) frame, word-wide sync, **external** frame sync. ACLKX/RCTL 0x81 = **external** bit clock. So
the DSP is an I2S slave; BCLK/FRM/MCLK come from elsewhere (most likely the FPGA, which also
clocks the DACs). McASP1 (the SCIF5 command link) is a clock slave too: SRCTL1 = TX, SRCTL2 = RX,
external clock and sync, so the CPU clocks every link frame.

Consequence: speaker and AGC audio go DSP → FPGA → DAC and never touch the CPU. The CPU gets
DX_REC/DX_FMT on its SSIF receive side (the spectrum-scope ring) and feeds DR_AF/DR_RSV to the DSP.

## DSP → CPU audio (SSIF receive) and the QSO recorder feed (2026-09-24)

Pins (user's schematic reading): **DFX_DET = DSP pin 113, DFX_AGC = DSP pin 111** (→ FPGA → FPX_DET /
FPX_AGC → IC991 / IC971). The spacing from the known pins (116/117/118/120 = AXR0[4]/[5]/[6]/[7])
suggests 113 = AXR0[2] and 111 = AXR0[0]. That's inferred, not checked against the datasheet. Both
are DSP TX serializers either way.

CPU side (body.bin), one driver cluster at 0x2005f880–0x200607xx:
- `FUN_200605fc` (bring-up): SSIFCR_0 = 0xCC (TX and RX interrupts), SSIFCR_1 = 0xC4 (RX only), DMAC
  channels 3/4/5. The literal pool holds SSIFRDR_0 0xE820B01C, SSIFRDR_1 0xE820B81C, SSIFTDR_0
  0xE820B018, and buffers 0x203faf40/b180/b3c0/b840/ba80/bcc0.
- It exposes a ring at 0x203fbdc0: 8 × 72-byte blocks (36 int16), write index +0x240, read index +0x241.
  The reader is `FUN_2005fb64`, whose only caller is `FUN_20067254`, which is called from `FUN_2006759c`.
- `FUN_20067254`: per block, `FUN_20066fc4` reduces 36 → 6 samples. Those go to
  (1) `FUN_20008868` → the FFT task named `spectrum_scope_fft_task`, which is therefore an **audio**
  FFT; and (2) `FUN_20066ed0`, which packs them into 216-byte blocks (mode 3 = zeros, i.e. mute; one
  mode scales by 0xB5/256 = −3 dB). `FUN_20066f18` then stores each block as a 0xDC-byte record in a
  **circular buffer of 0x77A records**: 1914 × 108 samples, about 26 s at an assumed 8 kHz. This
  looks like the QSO recorder's pre-record capture and is very likely the missing audio source of
  `voice_recording_file_task` ([[kernel-rtos]]). That last link isn't proven.
- Resolved in the next section: the ring is DX_REC L, and the rates are pinned.

## The CPU ↔ DSP audio link, both directions (2026-09-24, later)

Two independent reads agree: the CPU side from body.bin (Ghidra, names now in the DB) and the DSP
side from the DSP Program (tic6x disassembly, by a subagent, with key constants spot-checked).
Confidence: ✅ code on both sides agrees, 🟢 one side plus inference, 🟡 guess.

**Framing ✅.** I2S, 2 × 32-bit slots per frame, **96 kHz frame rate**, clocked externally (the
FPGA, probably). Both ends are clock slaves. Data is 24-bit left-justified: the DSP masks words
with 0xFFFFFF00 at 0x118123a0, and the CPU uses the top 16 bits (SSICR 0x3c2b0033: DWL 24,
SWL 32). The rate comes from both sides at once. The CPU's recorder WAV header
(`wav_write_fmt_8k_mono16` 0x20069008) is 8000 Hz mono 16-bit, built from 1 in 12 frames. The
DSP's tone and ADPCM generators run at F/12 with pitch/8000 phase steps, and its filter cutoffs
only make sense at 96/48 kHz. The effective sample rates are:

| Rate | What runs at it |
|---|---|
| 96 kHz | frames |
| 48 kHz | CPU-facing payloads (every 2nd frame) |
| 12 kHz | DSP demod block rate (8 frames per EDMA event pair) |
| 8 kHz | recorder, voice memory, CPU → DSP playback |

**Transport.**
- CPU: DMAC ch3 (SSIF0 RX), ch4 (SSIF0 TX) and ch5 (SSIF1 RX), set up by `ssif_dmac_ch345_setup`
  0x2005ff1c. Each has two register sets over 0x240-byte buffers (72 frames = 0.75 ms), CHCFG
  REN|RSW, so they ping-pong. DMARS: 0xe2 = SSIF0 RX, 0xe1 = SSIF0 TX, 0xe6 = SSIF1 RX.
  - Buffers: RX0 0x203faf40 / 0x203fb180; TX0 0x203fb3c0 / 0x203fb600; RX1 0x203fb840 / 0x203fba80.
  - No DMA interrupts: the 250 µs TGI3A tick ISR (0x20005bd4) polls CHSTAT END/SR and runs the
    three pumps, gated by 0x2039038c.
- DSP: EDMA3 PaRAM sets 0/35 (RX, AREVT0) and 1/33 (TX, AXEVT0), ping-pong. One event = one slot,
  moving one word per active serializer. A block is 8 frames. The main loop 0x11812668
  deinterleaves the block into a struct at 0x11818bd0 (0x11812324), then processes it at
  0x118104c0.

**Channels:**

| Net | Dir | Slot | Content | CPU side | DSP side |
|---|---|---|---|---|---|
| DX_REC (AXR0[4] → SSIF0 RX) | DSP→CPU | L | **RX audio**, taken before AF gain and low-passed. During TX it's the CW sidetone instead ✅ | `ssif0_rx_pump_dx_rec` 0x20060614 → 48 kHz ring 0x203fbdc0 (8×36) → `qso_recorder_rx_audio_block` 0x20067254: audio FFT (48 k and 8 k) + QSO recorder (36→6 ⇒ 8 kHz) | struct+0x180, 0x11811224 |
| DX_REC | DSP→CPU | R | **mic/TX modulation audio** 🟢 (the DSP's per-block scalar struct+0x274, ×4 interpolated) | ring 0x203fc002 (2 readers): `voice_tx_record_from_mic_block` (TX voice memory, 8 kHz), `voice_tx_record_mic_peak_level` (level meter on the record screen) | struct+0x1a0, 0x11810b34 |
| DX_FMT (AXR0[6] → SSIF1 RX) | DSP→CPU | L | per-mode demod output ×7.5, 0 in TX. An FIR variant is used for modes 0x0b–0x0d 🟡 | `ssif1_rx_pump_dx_fmt` → ring 0x203fc246 (2 readers): the RTTY decode screen's tuning scope and the CTCSS detector ✅ (see "DX_FMT consumers and the RTTY receive path" below) | struct+0x1c0, 0x118117f4 |
| DX_FMT | DSP→CPU | R | never written (0) | not read | struct+0x1e0 |
| DR_AF (SSIF0 TX → AXR0[5]) | CPU→DSP | L | **playback to the speaker** (recorder playback) ✅ | `ssif0_tx_pump_dr_af` 0x20060778 pops `txL` ring 0x203fbcc0 (13×6) | even samples → LPF 3.6 kHz → speaker mix ×0.703 (AXR0[2] R) and →0x1180fdd8 |
| DR_AF | CPU→DSP | R | **audio to the transmitter** (TX voice memory) ✅ | pops `txR` ring 0x203fbd5e | even samples → LPF → ×P[0x4b] byte1/255 (MOD level) → struct+0x298 → TX mode code |
| DR_RSV (SSIF1 TX → AXR0[7]) | CPU→DSP | L/R | **unused** ✅ | no SSIFTDR_1 reference; SSIFCR_1 is RX-only | deinterleaved, never read |

Which slot carries the playback: `voice_play_to_dsp_tick` (0x20067458) pops 36-sample records
(0x4c bytes, 2000-record ring) and pushes them to txL, or to txR when `FUN_2004b5d0` (byte
DAT_2004bc58+2) is set, i.e. transmitting. The CPU sends 8 kHz as a 96 kHz stream: each sample
is written to 2 frames, then 10 zero frames follow. The DSP reads only the even frames, so it
sees 48 kHz zero-stuffed ×6 and interpolates with its 3.6 kHz LPF (its ×0.138 gain is close to
1/6). When nothing plays, the pops return zeros, i.e. silence.

**Who feeds ring B, and a slot caveat (2026-11-23).** Ring B is fed only by the voice-memory
keyer: `voice_play_to_dsp_tick` pushes to it while the keyer's state (`0x203902c9[2]`, the
byte `FUN_2004b5d0` tests) is non-zero, from frames the audio player (`0x20047c68`) decodes
from `VoiceTx\voicetx<n>.wav` into the ring at `0x2047943c`; the supervisor `0x2004b8e8` steps
that state and raises the PTT request the arbiter (`0x200653c8`) keys on. This answers the
ownership question zarthur's research left open (native-playback-queues.md, MIT). Live in the
emulator: CI-V `28 00 01` keyed the radio and ring B carried the file's 1 kHz. The L/R labels
above follow the DMA buffer's word order; the SSIF0 bring-up (`0x2006003c`) writes one 0 to
SSIFTDR straight after TEN, before the DMA starts, so on the wire every DMA word is one slot
later than its buffer position. The radio works, so its DSP takes ring B to the modulator
whatever it calls that slot; the emulator's `dsp.c` takes slot 0 for it since then. The SDK's
transmit path rides this keyer (`sdk/api/tx.md`).

**Other DSP-side facts:**
- In-band control from the FPGA, on AXR0[3] L's low byte: `idx<<4 | val` goes into a 16-byte
  table at 0x1181ec68. It carries the FPGA version the 0xE0 identity reply reports, and idx 15
  bit 0 becomes C1 bit 31.
- The speaker path (AXR0[2] R) mixes RX audio, DR_AF L and an **IMA-ADPCM decoder**
  (0x11810d88) fed by opcode 0x48 bytes, most likely the voice synthesizer.
- AXR0[0] R is a ramped AGC control word (DFX_AGC 🟢).

**Emulator before the model (see below) ✅ (QMP):** DMAC ch3/4/5 are programmed exactly as above, but SSIF0/1 are
unmodelled (they read 0). Bring-up waits for 10 edges on each word-select pin, PPR2 bit 9
(P2_9 SSIWS0) and PPR3 bit 5 (P3_5), under a 1 ms MTU2 ch0 timeout (FUN_20063448(32000) /
flag 0x203903ac). The pins never move, so bring-up times out and the pump gate 0x2039038c stays
0. To bring audio up, a model needs:
- toggling word-select levels (derive them from the virtual clock at 96 kHz, no timer);
- SSIF registers;
- DMAC ch3/4/5 register-set ping-pong with CHSTAT END/SR, at one buffer per 0.75 ms (one ptimer
  per buffer, not per frame);
- a fake-DSP producer for DX_REC/DX_FMT.

**Model (built 2026-09-24) ✅:** `hw/rza1/ssif.c`, the gpio.c word-select pins and
the dmac.c streaming channels implement the list above; details and knobs are in
`machines/ic7300/README.md` ("the DSP audio link streams"). A 1000 Hz DX_REC L tone arrives at
exactly 1000 Hz in both the 48 kHz ring and the 8 kHz recorder staging.

**Stimulus files (2026-09-25) ✅:** the fake DSP can instead play an audio file (.au/WAV, 16-bit,
resampled to 96 kHz) into any RX slot: DX_REC L/R and DX_FMT L/R. Set it with `RZA1H_AF_FILE` etc.
at boot, or at runtime with `qom-set /machine/dsp af-file`. The file arrives in the 48 kHz
ring sample-accurately at unity gain (`tools/audio_stimulus_check.py`, ncc ≥ 0.989; the limit
is the 0.01 FS noise floor). Knobs: `machines/ic7300/README.md`. Next: feed the CW/FT8/SSTV test
files into DX_FMT and see which of its two readers (FUN_20020e18, FUN_200635ec) reacts. Done,
next section.

## DX_FMT consumers and the RTTY receive path (2026-09-25)

**DX_FMT has exactly two CPU readers**, and neither is a text decoder. Both are confirmed live
with stimulus files (`machines/ic7300/tools/decode_stimulus_test.py`, all 13 checks pass):

| Reader | Runs when | What it does | Live result |
|---|---|---|---|
| `rtty_scope_dx_fmt_reader` 0x20020e18 → `rtty_scope_decimate8` 0x20020d80 → `rtty_scope_fft_1024` 0x20020a50, driven by `rtty_decode_scope_tick` 0x200211c4 | mode class 2 (RTTY/RTTY-R, table 0x2018b548) **and** screen state 0x203de180 = 10/12 (MENU > DECODE); enable flag 0x203a2de5 | ÷8 to 6 kHz, 1024-point FFT once per fill, bins 0x145–0x1ad (1.90–2.52 kHz) → 105 dB bytes at 0x203a2bdd → averaged (1–4) spectrum + 78-line waterfall on the decode screen | the user's RTTY sample shifted to 2125/2295: peaks at 2127–2133 / 2297 Hz; the scope and waterfall draw |
| `ctcss_dx_fmt_reader` 0x200635ec → `ctcss_resonator_sample` 0x20063e5c, in `ctcss_detector_tick` 0x200636b0 | FM with TSQL on: `FUN_200527b8` calls `ctcss_detector_start` 0x20063548(tone index) → `ctcss_detector_config` 0x200639d0(tone×10, 1); state byte 0x203fc6e7 = 1 (7 = another user, likely tone scan) | fractional resampler (step 0x203903d8) → tuned IIR resonator at the tone from the 50-entry CTCSS table 0x2018b558 (670…2541 = 67.0…254.1 Hz) → ±60 limiter ring → "tone present" 0x203fc6f3 | TSQL 88.5: 88.5 Hz detected at 0.1 and 0.01 FS; 85.4, 91.5, 100 Hz and silence rejected |

**RTTY text is decoded on the CPU, but not from DX_FMT** ✅ (static; the live half is blocked,
see below). The DSP demodulates FSK and drives the mark/space bit onto a GPIO wire. The CPU
does the rest:

1. **DSP**: mark/shift config at 0x11801250 picks mark from the float table 0x11825048 (1275,
   1615, **2125**, 1700, …) and shift from 0x11825250 (**170**, 200, 425, 850), and computes space
   = mark + shift. Mode 4/5 of the 0x22 jump table install DP+51 = 0x1180282c (every other mode
   installs 0x1180a12c). That callback is an envelope/level detector writing C1 byte 1. The code
   that drives the RTD output wasn't located (candidate: the shared per-block function
   0x1180a140). DSP side from a Sonnet subagent; the two float tables are verified in
   `front_cpu.bin`, the rest isn't.
2. **Wire**: `RTD` = P8_7 (DSP `GP7[7]`/`EMB_A[5]`), read as PPR8 bit 7 (0xFCFE3220).
3. **Sampler**: `rtty_rx_timer_start` 0x200b0850 sets TGRA_1 = TCNT_1 + 8000 and registers
   event 0x92 = GIC 146 = **MTU2 ch1 TGI1A** (TCR_1 0xFCFF0380, TIER_1 0x384, TSR_1 0x385, TCNT_1
   0x386, TGRA_1 0x388, per the SVD). Its ISR `rtty_rx_tgi1a_sample_rtd` 0x200b0ad8 re-arms +8000
   (1 ms) and passes the pin level to `rtty_rx_uart_bit` 0x200b0928.
4. **UART** (state 0x20414c3c): a start bit is a 1→0 edge. The first data bit is sampled 33
   ticks later, then one every 22 ticks (22 ms = 45.45 Bd). 5 bits are shifted into +5 and the
   stop bit is checked. Then code → +6, +7 bit 0 = new, bit 1 = framing error.
5. **Baudot**: `rtty_rx_baudot_to_ascii` 0x200b0bdc handles 0x1b = FIGS and 0x1f = LTRS. It maps
   the rest through the **interleaved** table 0x20335f20 (`code*2 + shift`: `E3`, `\n\n`, `A-`,
   …; interleaving is why a plain ITA2 string search missed it) into a 16-entry ring 0x203df1e2
   (write index 0x203df1f2).
6. **Display**: `rtty_decode_rx_char_drain` 0x200137e0 → `rtty_decode_rx_char_filter` 0x200135ac
   (CR/LF handling) → `rtty_rx_char_append` 0x20014604 (attribute 2 = receive colour; TX echo
   uses 3) → decode screen text + log.

The RX-enable decision (0x20414c3c byte 0) lives in the same Ghidra function,
`rtty_rx_enable_and_decode`: its entry is 0x20184970, and its body also covers the Baudot code at
0x200b0bdc, which carries the label `rtty_rx_baudot_to_ascii`. It needs byte 0x203def00+0x2df and a few flags; it then calls
`rtty_rx_timer_start(2, …)`.

**In the emulator** ✅ (2026-09-25): the RX path decodes end to end.
- `mtu2.c` models ch1: TSTR = 0xc3 at runtime, i.e. CST1 is set by init, and TGRA_1 advances by
  8000 per ISR run.
- `ssif.c`'s fake-DSP demodulator drives RTD from the fmt source. It is active only while the
  fake DSP's mode, opcode 0x22 byte 1, is 4 (RTTY) or 5 (RTTY-R). CI-V `06 08` gives DSP code 5,
  confirmed by the inversion working.
- Polarity: mark = 1, and mark is the lower tone.
- The user's 10 s sample decodes on screen to "WELCOME TO WIKIPEDIA, THE FREE ENCYCLOPEDIA
  THAT". The spectrum-mirrored copy decodes to the same text in RTTY-R. An offline Python copy
  of the demod plus the firmware's UART logic produces the identical string.
- Decode-screen text: the text object at 0x20397166 (`DAT_20013d14`), plain ASCII.
- Open: how the real DSP picks mark/shift. The CPU presumably sends the RTTY DECODE SET
  settings in some opcode; the model uses env knobs instead.

## CI-V settings sweep: what reaches the DSP vs the FPGA (2026-09-24)

`machines/ic7300/tools/civ_dsp_sweep.py` boots the emulator with SCIF0 (CI-V) on a socket, sends one
CI-V command per step (`tools/civ.py`), and collects the device debug lines logged during that step.
To make CI-V work, `scif.c` gained RXI for chardev bytes and the **single-wire bus echo**: the
firmware's CI-V transmitter waits for each byte to come back before sending the next. The synthetic
EEPROM leaves the CI-V address at **0x00** (real default 0x94). Replies were correct: 03 →
14.100.000, 04 → USB FIL2, 19 00 → 0x94, 27 10 → scope OFF (the default).

**Scope settings never reach the DSP.** They go to the **FPGA over RSPI2** (the SCP* pins) as
short frames `[type][payload][seq<<4][0x90]`, where the sequence nibble increments per frame:

| CI-V change | RSPI2 frame |
|---|---|
| scope ON (27 10 01) | `00 06 00 05 dc 00 32 10 90` (2nd byte 06, 16 on later ONs) |
| center mode (27 14 00 00) | `01 00 05 dc 00 32 .. 90` |
| fixed mode (27 14 00 01) | `01 28 d9 e0 00 00 .. 90` |
| scroll-C / scroll-F | like center / fixed |
| span ±5/10/25/50/100/500 kHz | `04 hh ll .. 90`, hhll = half-span / 50 Hz (0x64…0x2710); `00 32` above = the ±2.5 kHz default |
| speed, hold, edge | nothing on any link (the CPU handles them) |

So the band scope is fed by the FPGA, and emulating it means modelling FPGA replies on RSPI2 MISO
(SCPR). The DSP's SSIF audio stream feeds the separate *audio* FFT (see above).

**Mode changes drive the DSP** (opcode 0x22 byte1 = mode code, confirmed):

| Mode | 0x22 | Other words that changed |
|---|---|---|
| USB | `22000000` | 21 `096001` |
| LSB | `22010100` | 21 `096201` |
| CW | `22020200` | 00 `600406`, 01 bit 3 set (`89`), 21 `000201`, 40 `5555` |
| RTTY | `22040400` | 10 f+1275 Hz (mark offset), 00 `400c06`, 21 `088201`, 23 cleared |
| AM | `220a0a00` | 00 `400406`, 20 `027804`, 23 `00ff00` |
| FM | `220c0c00` | 00 `400506`, 21 `000027` |

Frequency changes send the two 0x10 words (high half first): 7.100 MHz → `1000006c`, `1080e300`.

## Transmit, keying, squelch and the announcer on the link (2026-11-22)

Traced live (RZA1H_DEBUG=dsp; CI-V, the TRANSMIT key, CI-V 17, RTTY RT1, SPEECH) and in v1.42;
the emulator model is `machines/ic7300/hw/dsp.c` "The transmitter" / "The voice announcer".

| Word | Meaning |
|---|---|
| 0x00 bit 23 | really transmitting (also selects the C2 fallback = COMP meter in C2 byte 2). An inhibited PTT never sets it |
| 0x00 bit 21 | CW keyer element down (also with break-in off) -> sidetone |
| 0x00 bit 16 | CW RF key (about 46 ms longer than bit 21) |
| 0x00 bit 15 | RTTY TX space bit, from the CPU's 45.45 Bd engine on MTU2 ch1 (0x200b09d4) |
| 0x00 bit 10 | receive audio open: cleared when the CPU's squelch shuts and for all of TX |
| 0x01 bit 7 | cleared at every PTT (inhibited or not) |
| 0x40 bits 19..16 | COMP level, 0 = off |
| 0x41 byte 1 | (CW pitch - 300) / 5 |
| 0x48 | announcer phrase: bits 21..8 phrase (0 = stop), 22 fast, 23 other language, byte 0 level. The DSP plays IMA ADPCM clips (8 kHz, low nibble first) from DSP Data: a 776-entry (offset, 16-bit-word length) directory, four entries per phrase; digits are phrases 0x14..0x1d. C0 bit 8 = "speaking", which the CPU waits on between phrases |
| 0x49 | b2 VOX gain, b1 anti-VOX, b0 VOX voice delay (see "The CPU's parameter table"). The trip comes back in C0 byte 0 bit 5 (anti-VOX bit 4); see "Gaps closed" |
| 0x4a byte 0 | MIC gain |

RF POWER is not on the link or the FPGA: it reaches the PA through the bus latched by DSTB, which
loads `IC121`, an `R2A20169SA` serial DAC (IC-7300 Service Manual S-15218XZ-C1, p. 63), as POCV and
DRIV ([[ic7300-signal-chain]], "What the firmware writes to IC121, and when"). The meters come from the ADC (AN0 Vd, AN1 Id,
AN2 heatsink, AN3 FORL, AN4 REFL, AN5 ALC) through the EEPROM adjustment block at 0x3ec0, and
CI-V 15 11..16 report the meters' 16383 scale as y * 241 / 16383.

## Receive settings, decoded (2026-11-22)

`machines/ic7300/tools/civ_dsp_sweep.py --table dsp` swept every receive control across its
range in each mode (raw: [assets/2026-11-22-civ-dsp-receive-sweep.txt](assets/2026-11-22-civ-dsp-receive-sweep.txt)).
The fields fit the radio's own numbers exactly at every point checked; `fake_dsp_describe()`
in `machines/ic7300/hw/fake_dsp.c` decodes them, `/machine/dsp` `dsp-state` shows them, and the
live receiver's IF DSP (`tools/rf_dsp.py`, through rf.c's "dsp" line) applies them.

| Word | Field | Meaning (audio Hz unless stated) |
|---|---|---|
| 0x20 | bits 8..0 = L, 17..9 = H | the passband in force, **twin PBT and IF shift included**: upper edge 25·L, lower edge 25·H − 8000. SSB FIL2 2.4k `2002986c` (a word value, not a code address) = 300..2700; AM 9k = −4500..4500; CW 600 Hz at pitch 600 = 300..900; RTTY 2.4k = 1000..3400 (centre 2210). The edges come from the PBT producer 0x20027b2c (READ; see "The CPU's parameter table") |
| 0x20 | bit 23 / bit 22 | SOFT / inverted sideband (LSB; also CW and RTTY, received on LSB by default) |
| 0x21 | bits 5..0, 23..12, 9 | narrow filters (≤ 500 Hz: index 1..10 = 50..500 Hz) and FM (39/29/23 = 15/10/7 kHz) instead of 0x20; bits 23..12 the passband centre in 10 Hz (SSB 150, CW the pitch, RTTY 221); bit 9 the sideband. 0x20 and 0x21 reset each other: the newer is in force |
| 0x22 | byte 0 | SSB TX bandwidth: 0x13 WIDE, 0x19 MID, 0x1c NAR (RX: unchanged) |
| 0x23 | bits 7..0 | AGC time constant, one table for every mode: 0.1 0.2 0.3 0.5 0.8 1.2 1.6 2.0 2.5 3.0 4.0 5.0 6.0 7.0 8.0 s (SSB F/M/S = 2/7/12, CW 0.5 s = 3, AM 9/11/13); 0x00 bit 8 = AGC on (clear = OFF) |
| 0x23 | byte 1 | RF gain 0..255 |
| 0x24 | byte 0, byte 1, bits 19..16 | NB level 0..255, NB width 0..255 (menu 1..100), NB depth 0..9 (menu 1..10); 0x00 bit 14 = NB on |
| 0x4c | bits 3..0 | NR level 0..15; 0x00 bit 13 = NR on |
| 0x00 | bit 12 / bit 6 | auto notch / manual notch on |
| 0x25 | bits 9..0, sign bit 23, bits 17..16 | manual notch frequency in 5 Hz (POSITION 128 = 1500 Hz, 20 Hz per step, 0 = −1040 Hz clamped); width 2 WIDE, 1 MID, 0 NAR |
| 0x41 | byte 1, bit 7 | CW pitch (pitch − 300)/5; RTTY twin peak filter |
| 0x40 | byte 0 | RX tone: bass low nibble, treble high nibble (0..10 = −5..+5) |

The IC-7300 has no APF (that is the IC-7610/9700); the RTTY twin peak filter is its nearest.
Squelch stays the CPU's (0x00 bit 10, above); AF gain is 0x42 byte 0 (above).

## The CPU's parameter table (2026-12-27)

The words above leave the CPU from one table. Tags: READ = seen in v1.42's code (`body.bin` at
0x20005000); EMULATOR = seen running stock 1.42 under `-icount shift=1,sleep=off`, by changing one
control at a time and reading the whole table over QMP before and after
(`machines/ic7300/tools/dsp_table_sweep.py`; USB, CW and RTTY runs, plus levels at 0/64/192/255 with
the owning function on); INFERRED.

- **24 slots of one u32 each** at 0x20414c88, shadow at +0x60 (READ). Built by 0x200b1540, diffed
  against the shadow and sent by 0x200b11c0 (slot 0 has a fast path at 0x200b1140), and rebuilt from the
  settings by `dsp_param_table_rebuild_from_settings`, which starts at **0x200b18c0** and ends with
  `b 0x200b11c0` at 0x200b2328. The rebuild writes slots 0-21 only.
- The literal 0x20414c88 is used by those three functions alone. 0x62 (slot 22) is a constant bare
  opcode, sent once at boot (READ). **0x6b is not**: it is also sent outside the table, by the tick tail
  at 0x200b14e0-0x200b1538, during the Total Gain adjustment ("Gaps closed"; corrected 2026-12-27).
- A "25-entry table" quoted elsewhere is probably a count of the distinct opcodes seen at boot, which
  include 0x21 (it shares slot 2 with 0x20) and 0x10 (frequency, sent outside the table).

| Slot | Op | What moves it (EMULATOR unless tagged) |
|---|---|---|
| 0 | 0x00 | bit 14 NB, 13 NR, 12 auto notch, 6 manual notch, 11 RTTY, 10 squelch open; PTT: bit 23 TX, bit 22 RX (0x00400506 → 0x00800110 SSB / 0x00800116 CW / 0x00800916 RTTY) |
| 1 | 0x01 | RX 0x89, TX 0x08. Bit 5 calibration marker (1A 05 0057), bit 4 ACC/USB output = IF (0059), bit 6 beep/speech to ACC/USB (0062), bit 3 cleared once RX bass or treble is off centre, bit 7 monitor on in TX, bit 8 IP+ (READ, 0x200b1c30, from 0x203def41) |
| 2 | 0x20 / 0x21 | the passband; see "Receive settings". 0x21 replaces 0x20 for narrow filters and FM: b0 = width/50, bits 23..10 centre in 2.5 Hz units, bit 9 sideband; FM FIL1/2/3 = 0x21000027/1d/17 |
| 3 | 0x22 | b2 = b1 = DSP mode (LSB 01, USB 00, AM 0a, CW 02, CW-R 03, RTTY 04, RTTY-R 05, FM 0c FIL1 / 0b FIL2-3); b0 bits 1..0 TX low-cut, 3..2 TX high-cut index, 5..4 rise time (0162) |
| 4 | 0x23 | b1 RF gain (0xff when 0025 makes the knob SQL), b0 AGC time constant |
| 5 | 0x24 | b0 NB level, b1 NB width, b2 NB depth |
| 6 | 0x25 | manual notch: 0 when off; bit 23 sign, low 10 bits ≈ 4·pos − 212, flipped on lower-sideband modes |
| 7 | 0x27 | no CI-V control. READ (0x200b1f20, default 0x27008080): b1 = cal byte 0x8c with the preamp off, 0x8d with P.AMP 1/2 (preamp from 0x2004bd78: 0x203902f9 bits 1..0, or 0 with ATT on); b0 = cal 0x8e + band group (0 HF, 1 6 m, 2 4 m). The cal bytes are staged from the adjustment block at 0x20052660-78 into 0x203df1b6/7/8. INFERRED: the service manual's "Total Gain PRE OFF / PRE1". 0x27000000 in the emulator, whose EEPROM is uncalibrated |
| 8 | 0x40 | **b0 = RX bass (low nibble) / treble (high nibble)**, b1 = TX bass / treble, b2 = COMP level 0..10 while COMP is on. Each mode's own items feed it |
| 9 | 0x41 | b1 = (CW pitch − 300)/5; b0 bits 3..2 RTTY mark, 1..0 shift, bit 7 twin peak; b2 = 0x08 (READ r4+0x2b8; meaning OPEN) |
| 10 | 0x42 | b0 AF; b2 beep and b1 sidetone attenuation that follow AF while the 0022 / 0159 level limits are on, 0x80 when off |
| 11 | 0x43 | 0x43640000 then 0x43000000 on each key beep. READ: b2 = 0x203df1fa, the current beep tone step (0x2000a248 returns 0x20396ac8+9 while the beep is active; sequenced by 0x2000a0f0 from 0x2039002a). INFERRED: beep pitch |
| 12 | 0x44 | b2 beep level (setting 0x203de4eb), b1 sidetone level (0x203de716) |
| 13 | 0x48 | voice announcer, as above |
| 14 | 0x49 | b2 VOX gain, b1 anti-VOX, both on one inverse curve (0/64/128/192/255 → 0xff/0x95/0x2b/0x19/0x06); b0 **VOX voice delay** 0..3 (1A 05 0192, which also clears 0x00 bit 2 and sets 0x4a b0 = 0x80 in RX). VOX delay (0191) is the CPU's hang time and sends nothing (EMULATOR, 2026-12-27) |
| 15 | 0x4a | RX 0x4a006400; TX 0x4a6464xx, b0 = mic gain (b1/b2 = 0x64 from r4+14/15, meaning OPEN) |
| 16 | 0x4b | no control found. READ (0x200b215c): b1 = 0x203df208, written at 0x2001fe68: byte 0x203de1c9 (set to 0x80 at 0x200352c4 and 0x20067560) only when transmitting (0x203902d4 bit 7) with 0x203903f6 bit 12 set, else 0. Bit 12 is copied from 0x203903f4 (0x20065930) and set at 0x20065484 when 0x203902cc != 0, a mode check passes and setting bit 0 via 0x2001fc60 (table 0x2018c540) is set. Function OPEN |
| 17 | 0x4c | b0 = NR level 0..15 while NR is on |
| 18 | 0x4d | b0 = 0x80 = monitor level (setting 0x203de739, staged to 0x203def2c at 0x200522d8) while transmitting with monitor on, else 0. READ (0x200b21f8): sent only with 0x2039077e bit 4, the TX record's 0x204159c0 flag 0, [sp+8] != 1, and sl bit 1 (or 0x203def52 & 0x1000 with 0x203def42 set) |
| 19 | 0x4e | not reached in any sweep. READ (0x200b2220): b0 = (u16 0x203def34 − 300)/5, the same value as 0x41 b1, written only when r6 bit 7 and 0x01 b0 bit 1 are set. INFERRED: CW pitch |
| 20 | 0x4f | RX HPF / LPF of the current mode (1A 05 0001/0010/0011): bits 9..5 HPF index, bits 4..0 LPF index with 25 (off) sent as 0. READ (0x200b2260): from 0x203de4cc[k] / [k+5], k from table 0x2018b530[3·mode+1]; built when [sp+0x10] == 0 and 0x01 bit 3 is set. LPF part also EMULATOR |
| 21 | 0x61 | never changed in USB/CW/RTTY sweeps. READ: rebuilt at 0x200b226c-0x200b2314 only for mode index 4 (INFERRED: FM, the only mode with tone squelch); b2 = 0x200b1790(tone), from r4+0x6d when r4+0x6c is set (bit 4 of the build flags) or r4+0x2b1 when r4+0x2b0 is set (bit 2): two tone sources, INFERRED repeater tone and TSQL. 0x200b1790 maps the CPU's 50-tone list onto the DSP's 52 (+1 from index 24, where the DSP has 150.0 Hz; 50 → 24). See the dispatch table for the DSP side |
| 22 | 0x62 | constant |
| 23 | 0x6b | bare at boot; set dynamically during Total Gain adjustment ("Gaps closed") |

No effect on the table in any mode tried (EMULATOR): RF power, key speed, break-in delay, monitor gain,
preamp, VOX on/off, break-in on/off, dial lock, RIT and ΔTX, 1A 05 0024. They go by other paths (FPGA or
the CPU's keyer); not traced.

**The PBT-to-edge producer** (READ) is 0x20027b2c (helper 0x20027aa8, setup 0x20027c3c), on struct
P = 0x203deec8: W = width (+2); S = step (+4), 50 Hz, or 200 for mode index 4; off = s8 at +6, for mode 2
with W ≥ 600 (W − 600)/(2S); C = centre (+8, from 0x200279ec); inner/outer = s8 at +0xa/+0xb, from
0x203de1f7 + 6·mode + 2·filter, used only when P[0] == 1. PBT is zeroed when record 1 byte 0 bit 0 is
set, or when 0x203902d4 bit 6 is set with bit 7 clear. With a = (inner + off)·S and b = (outer + off)·S:
lo = max(C+a, C+b) − W/2, hi = min(C+a, C+b) + W/2. The outputs at P+0x22..0x2b (lo, hi, width, centre,
shift = (a+b)/2) are copied to the DSP record at +0x24..0x2c by 0x200529cc, and 0x200b1d14-70 packs word
0x20 from them (bits 17..9 = (lo + 8000)/25, bits 8..0 = hi/25, both clamped to ±8000).

**VOX trip report**: found; see "Gaps closed" below. The candidate that stood here (reply word +7
bit 7 → 0x203df1ce) is the ADC overflow flag.

## Gaps closed (2026-12-27, second pass)

Same tags as above (READ, EMULATOR, INFERRED, OPEN). DSP addresses are DSP Program 3.11, disassembled
with a GNU binutils `tic6x-elf` objdump (it decodes the compact instructions `dis6x` is usually
needed for). EMULATOR runs: `dsp_table_sweep.py --groups entries`, `entrywide`, `autotune`, `ovf`,
`vox`, which also diff the 27 setting bytes at 0x203de732.

### The "~24-entry table at 0x20199fb0" is not a DSP table (READ, EMULATOR)

0x20199fb0 is a ROM **level descriptor table**: 26 records of 28 bytes, {target address, size 1/2,
default, min, max, step, callback}, record 0 empty. Its setter is 0x20046bf0(id, value): the index map
0x200463d4 adds a mode group to ids 1 and 17 (0x2006237c, 0x20030364), the value is range-checked,
indexes ≥ 0x1a are refused, the record's callback runs (0x20045f64) and 0x203902d7 bit 6 (settings
dirty) is set; 0x20046c8c reads back. The 24-slot table at 0x20414c88 is the RAM DSP word table,
rebuilt (0x200b18c0) from the staged DSP record at 0x203def28 that 0x200522b0 fills from the
settings. So the records are settings, and the DSP opcode is wherever the staging puts each one:

| Rec | Setting | Control | DSP word (EMULATOR unless tagged) |
|---|---|---|---|
| 1-3 | RF power per mode group, 0x203de732-734 | 14 0A | none (IC121 DAC; callback 0x20045ecc copies to 0x203902e0/e1) |
| 4 | mic gain, 735 | 14 0B | 0x4a b0, TX only |
| 5 | COMP on, 736 | 16 44 | 0x40 b2 (= COMP level, 0 when off) |
| 6 | COMP level 0..10, 737 | 14 0E | 0x40 b2 while COMP is on |
| 7 | monitor on, 738 | 16 45 | none in RX; 0x01 bit 7 and 0x4d in TX |
| 8 | monitor gain, 739 | 14 15 | 0x4d b0, TX with monitor on |
| 9 | key speed, 73a | 14 0C | none (CPU keyer) |
| 10 | CW pitch 300..900 (u16), 73c | 14 09 | 0x41 b1, the 0x20 passband, the 0x10 frequency; 0x4e only during AUTO TUNE |
| 11 | twin peak, 73e | 16 4F (RTTY) | 0x41 bit 7 |
| 12 | NB level, 73f | 14 12 | 0x24 b0 |
| 13 | NB depth, 740 | 1A 05 0189 | 0x24 bits 19..16 |
| 14 | NB width, 741 | 1A 05 0190 | 0x24 b1 |
| 15 | NR level 0..15, 742 | 14 06 | 0x4c b0 |
| 16 | notch position, 743 | 14 0D | 0x25 low bits |
| 17-20 | manual notch width per mode group, 744-747 | 16 57 | 0x25 bits 17..16 = 2 − value |
| 21 | VOX gain, 748 | 14 16 | 0x49 b2 |
| 22 | anti-VOX, 749 | 14 17 | 0x49 b1 |
| 23 | VOX delay 0..20, 74a | 1A 05 0191 | none: the CPU's VOX hang time (read at 0x200655b0) |
| 24 | VOX voice delay 0..3, 74b | 1A 05 0192 | 0x49 b0; also 0x00 bit 2 cleared and 0x4a b0 = 0x80 |
| 25 | BK-IN delay, 74c | 14 0F | none (CPU keyer) |

A CI-V step of one moves nothing for records 6, 10, 15, 21 and 22: their settings are coarser than
the 0..255 level, so the sweep steps them to 0 and 255.

### Opcodes 0x61, 0x62, 0x6b, 0x80, 0x81, 0x4b

- **0x80, 0x81: dead** (READ). The CPU never sends them; the DSP handlers store the word and nothing
  reads P+0x6c / P+0x70.
- **0x4b: dead on the DSP side** (READ). No reader beyond the handler's store. CPU source as in the
  parameter table (b1 = 0x203df208, TX only).
- **0x62** (READ, EMULATOR): only the bare 0x62000000, once at boot. The handler maps the nibble to a
  2-bit category and two table words (0x11824e48 → 0x1181b0b8); nothing else reads P[0x62]. With the
  nibble always 0, function OPEN.
- **0x61: tone squelch** (READ, meaning INFERRED). DSP: byte 2 indexes 52 floats at 0x11823638 that
  are f / 6000: 67.0 … 254.1 Hz (the CTCSS set, 150.0 included) and 1750 Hz; bits 8..0 go through a
  Golay (23,12) encoder with the DCS polynomial 0xC75 (0x118053dc-0x1180540c), complemented when
  bit 9 is set, into DP+1044. A second reader, 0x1180308c, uses byte 2 while P[0x00] bit 17 is clear.
  CPU: built only for mode index 4 (INFERRED FM) at 0x200b226c-0x200b2314, from one of two tone sources
  (r4+0x6c/6d or r4+0x2b0/2b1), through 0x200b1790, which steps the CPU's 50-tone list past the DSP's
  150.0 Hz entry (+1 from index 24). Not exercised in the emulator (no FM tone sweep).
- **0x6b: Total Gain adjustment** (READ). Sent outside the table by the tick tail at 0x200b14e0
  when 0x20390719 bit 6 is set and 0x203df1c0 is non-zero: bit 1 = 0x203df1c1 (run), bit 0 =
  0x203df1c2, bits 7..2 = 0x203df1c3; then 0x203df1c0/c4 are cleared. 0x20008028 (run, bit 0 = 0,
  parameter 31) and 0x20008084 (bit 0 = 1) start it; they are entries 13 and 14 of the action table
  0x2018921c, dispatched by 0x200071ac for the adjustment-mode state at 0x20390b18, and the item
  table 0x20188ec8 gives them to items 68-71, the "Total Gain PRE OFF / PRE1" ref and set items
  (ref → 0x20008028, set → 0x20008084). 0x20006e70 stops it. On the DSP the handler starts or
  stops the measurement (dispatch table); 0x11803b08 (struct 0x118185c0: +12 running, +16 state,
  +20 countdown, +24..28 saved values) measures, writes the result to C4 byte 0 and its stage to
  C4 byte 1 bits 1..0, and puts P[0x27] / P[0x00] back. Not run in the emulator (needs adjustment
  mode).

### Reply slots C3 and C4 (READ)

- **C3** is written at 0x1180ddac-0x1180ddfa in 0x1180d9cc, only in CW / CW-R (P[0x22] byte 2 = 2
  or 3). Pitch = P[0x4e] bits 6..0 · 5 + 300 → DP+264; the audio is band-passed (biquads
  0x118004b8), a quadrature product goes through 0x11817900 (atan-like), clamped to ±0.9 and scaled
  to Hz against the pitch. C3 bits 9..0 = signed offset clamped to ±511, bit 15 = a level flag
  (DP+252 compare), stamp + 1. The CPU unpacks class 7 at 0x200b5028: bit 15 → 0x203df1f5, signed
  bits 9..0 → 0x203df1f6. INFERRED: the AUTO TUNE error. EMULATOR: AUTO TUNE in CW sends 0x01 b0
  bit 1 and 0x4e = 0x3c ((600 − 300)/5), then gives up after about 1 s (0x01 back to 0x89, beep
  0x43320000), since the fake DSP never answers C3.
- **C4's "counter" L[18]** (0x118185d0) is the state word of the 0x6b measurement. The ISR sends
  C4 while it is non-zero and clears it at 8 (one final report); the 0x6b handler sets 1 (start) or 8
  (stop) and 0x11803b08 advances it (7, 8). CPU side: class 8 in scif5_classify_reply 0x200b0dc4,
  taken only while 0x203def28 == 1: byte 1 bit 0 → 0x203906bf, byte 0 → 0x203906be, byte 1 bit 1
  → 0x203906c0, bits 25..16 → the class-1 S-meter halfword 0x20414c4e, flag 0x203906c1 = 1.

### C1 bit 31 is OVF (READ, EMULATOR)

The DSP's McASP receive code (0x11812574-0x118125d4) takes the low byte of one serial slot as a
tagged nibble (bits 7..4 index, 3..0 value) into a 16-entry table at 0x1181ec68 (the same table the
0xE0 identity reply reads FPGA version digits from), ORs entry 15 bit 0 over 7 audio blocks, and
latches the result in C1 bit 31. 1.42: class 9 is filed as class 1 (0x200b0dc4); 0x200b4fa4 copies
bit 31 to 0x203df1ce while receiving (0x204159c0 flag clear) with 0x2039077e bit 6 set; 0x20052ba4
copies that to 0x20390314 and marks the display dirty; CI-V 15 07 returns it (getter 0x2000f6b8, 15
xx table at 0x2018af10, sub-command list 0x2018b4b4) and the status block shows it (0x20039df8).
EMULATOR: with the fake DSP's `adc-overflow` set, 0x203df1ce = 0x20390314 = 1, CI-V 15 07 answers
01 and a red OVF appears left of the frequency; cleared, all back to 0.

### The VOX trip is C0 bits 5 and 4 (READ, EMULATOR)

DSP 0x11800148-0x1180020c compares a level against the thresholds the 0x49/0x4a handlers derive
(DP+1376/1384, DP+1380/1412; DP+1388/1389 = 0xFF "off" flags) and sets C0 byte 0 bit 5 (VOX) and bit
4 (anti-VOX). 1.42: 0x200b50a8 copies them to 0x203def54 / 0x203def55 on every reply; 0x2006c698
(called from 0x20052f3c) sets 0x203904c8 bit 5 when bit 5 is in, unless the anti-VOX hold (bit 6,
from bit 4 with 0x203903f1 bit 6) or the hold-off (bit 7, released when 0x203903bf reaches 20) is
set; 0x20065580 reads it (0x2006c794) when 0x203de175 bit 6 is set (INFERRED: the VOX switch) and sets bit 14 of the TX
request word, holding it for the VOX delay (0x203de74a) after it drops. The earlier note that C0 bits
4/5 were "not" the trip did not survive a run: EMULATOR, with the fake DSP's `vox-trip` set and VOX
on, the radio keys (CI-V 1C 00 → 01, 0x00 → 0x00800110, the usual TX words) and unkeys when it
drops; with `anti-vox-trip` set as well it stays in receive; with VOX off it stays in receive
(0x203904c8 bit 5 is set but not acted on).

The fake DSP knobs (QOM bools on /machine/dsp): `adc-overflow`, `vox-trip`, `anti-vox-trip`
(fake_dsp.h; tests in hw/rza1/tests/test_dsp_raw.py).

## Against a real IC-7300's captures (zarthur, 2026-11-23)

zarthur's ic-7300_firmware (MIT; research/native-receive-interface.md,
native-receive-target-capture.md, native-receive-v2-target-capture.md, native-dsp-ssif0-bridge.md)
recorded SSIF0 receive on a real radio running a modified 1.42 at 7.074 MHz USB-D: 512 DMA
records, 18,432 samples per stream. Read, not copied; compared with the model above and
measured on the emulator over QMP (rings 0x203fbdc0 and 0x203fc002, 1 kHz test tone at 0.25).

| | Real radio (zarthur) | Emulator | |
|---|---|---|---|
| Frame layout | CPU keeps the upper 16 bits of words +0 and +4 of each 16-byte group: every other 96 kHz stereo frame, ~48 k samples/s (47,999.91 Hz on an assumed 32 MHz counter) | the same firmware code; ssif.c delivers 32-bit L/R words at 96 kHz, 24-bit left-justified | same |
| Stream A (word +0, DX_REC L) | receive audio | the af source (tone, file or live receiver) | same |
| A and AF | non-zero at AF minimum: taken before AF gain | A peak 8483 / 8450 / 8489 at AF 0 / 128 / 255 | same |
| Stream B (word +4, DX_REC R) | all zero in receive | all zero in receive (no mic source; the mic slot gets noise only with a tone or file) | same |
| Recorder | every 6th A sample, phase 0, unity gain (3,024 matched) | the firmware's own 0x20067254 | same code |

What changed here: nothing in the SSIF model needed it. The difference was downstream, in what
the emulator offered as the USB codec's receive audio (the speaker, after AF); that is now
DX_REC L's content before AF (dsp.c `usbaf_frame`, README "USB").

Still open, on the radio as well as here:
- B in receive with someone speaking into the mic, or while recording a TX voice memory (the
  CPU's T-REC reads ring 0x203fc002, so the DSP must send the mic then; the command that tells
  it is not known). The emulator puts the panel's mic on B whenever one is open.
- Squelch, RF gain, AGC and other modes against A: zarthur's captures cover USB-D with the
  squelch open only.
- Whether the DSP repeats each 48 kHz sample into two frames or interpolates (zarthur's DSP
  contexts at 384-447 hold duplicated adjacent words). The CPU reads every other frame, so
  either gives the same A and B; the emulator makes a fresh sample per frame.
- How ACC/USB AF Output Level scales the codec's audio, and what the codec carries in TX.
- FM noise squelch: decoded and modelled, see "FM noise squelch" below. Still open: the real
  DSP's noise curve and sample rate (the model's are its own choices).

## FM noise squelch (2026-12-27)

Read in stock 1.42's code (CPU side, `body.bin` at 0x20005000), not seen on a radio; the
emulator path below was then checked live by `machines/ic7300/tools/fm_noise_squelch_check.py`.
Started from the OHS 7300 session's reading; corrections are marked.

| Step | Where | What |
|---|---|---|
| Answer | `scif5_classify_reply` 0x200b0dc4 | a class-1 (or 9) word with **bits 27..26 = 2**: byte 0 = noise sample, byte 1 = sequence. Byte 1 is compared with u16 0x203906c6 (0x100 = none yet); on a change, byte 0 goes to 0x200b5338 once per step of byte 1, **capped at 9** (catch-up for samples missed between answers). Bits 27..26 = 1 sets byte 0x203906bd instead (meaning unknown). The same word's bits 25..16 still feed the S-meter (0x200b4f4c takes them from every class-1 word), so S-meter and noise share C1 |
| Ring | 0x200b5338 | 10-entry byte ring 0x20414d91, write index 0x20414d9b, only while byte 0x203906eb != 0 (it is, in FM on the emulator) |
| Filter | 0x200b53b8 / 0x200b537c | y = (min(s,64)·0xa7feb + y·64192) >> 16 per sample, settling at ~512·s (64 → 0x7fcf); held while bits 7 and 6 of 0x2039071a are both set. FM only (0x200b1740: bit 6 of 0x20414cea and byte 0x20414cf5 ∈ {11,12,13,16}); otherwise y = u16 0x203df1b4 |
| Result | 0x200b510c → 0x20044124 | stored at 0x203df1d2 (unless byte 0x203df1d4 is set, when 0x200b53a4 loads y from 0x203df1d6); 0x20044124 copies it to 0x2039024c (store at 0x20044140) while 0x203df1d4 is 0 |
| Seed | 0x200522b0 → 0x20044100 | every settings rebuild (0x20052e44 → 0x20052b08 → 0x200522b0) stores 0x20044100's constant 0x428f to 0x203df1b4 at 0x20052654, unconditionally. Outside FM the filter copies it into y (0x200b5444); in FM y keeps its own value (preset to 0x7fff by 0x200b5314 at boot, from 0x2002acc0) until samples arrive |
| Decision | 0x2004424c | SQL (u8 0x203902e3, the CI-V 14 03 level unscaled) < 42: open. 42..84 in FM (0x203deebe >> 4 = 7): open while 0x2039024c >> 6 ≤ thr, thr = t0 − (t0 − t1)(SQL − 42)/43, + t2 while open. ≥ 85: the S-meter must clear its own threshold **and** noise ≤ t1 (+t2). Result in byte 0x203902d9 (1 = open), which drives 0x00 bit 10 |
| Thresholds | table 0x20199c38, **5 u16 per row** (10 bytes), row = 0x203deebe & 15 (0x20044148) | rows 0, 1, 2 = (212, 12, 32, 28, 4), (192, 10, 32, 28, 4), (122, 10, 32, 24, 4) = **FIL1/2/3** (READ: 0x203deebe is byte 1 of operating record 1, array 0x203deeb8 built by 0x20062140; high nibble the mode, 7 = FM; low nibble the filter, 0/1/2 = FIL1/2/3, which the CI-V reply sends as nibble + 1 at 0x2000b4f4). The decision uses t0, t1 and t2 (hysteresis). t3 and t4 are for the preset 0x20044164 (FM only, called from 0x20053700), which interpolates t0 + t3 and t1 + t4 the same way and stores the result << 6 as the starting noise value. In sample units (÷8) FIL1 opens at s ≤ 26 for SQL 42, s ≤ 2 at SQL 84, s ≤ 1 from 85 |

Corrections to the starting reading: the thresholds run the other way round from "≤ 24 at SQL
85+, ≤ 6 at SQL 10" (SQL under 42 never closes; the higher the SQL the quieter it must be, and
from 85 the noise must be almost nil as well as the S-meter over its point). 0x20044100 is a
function returning 0x428f, not a store. What the emulator really had before: **0x2039024c =
0x428f** (>> 6 = 266) in FM, constant, because C1's bits 27..26 and low half were always 0 and
no sample ever arrived, so every FM SQL from 42 up stayed shut whatever the signal.

Corrected 2026-12-27 (EMULATOR, write watchpoints with caller chains,
`machines/ic7300/tools/watch_writes.py`): 0x428f is there in FM **only after a boot in a non-FM mode**,
which is how the check and the earlier observation reached FM (boot in USB, then CI-V 06 05 01). The
non-FM filter path copied the rebuild's 0x428f (Seed, above) into y, and FM then kept it because no
sample ever arrived. A boot straight into FM gives **0x7fff** (y's boot preset), with 0x203df1b4 still
0x428f. Boot in USB: 0x2039024c is 0 (C runtime), then 0xffff (0x20044110, init 0x20044108 from
0x2002acac), then 0x428f. After a later switch to FM it stays 0x428f until the ring write index
0x20414d9b first moves (0x200b5364, from the C1 handler 0x200b0e84), then converges on the sample
level. The preset path 0x20044164 never fired in these runs (0x203df1d4 stayed 0).

The squelch is also forced shut (READ, gates in 0x2004424c) while:
- `0x2002c588` is true: 0x203d9d26 != 0, the internal tuner's tuning state machine (0x2002ea70,
  states 0-9; start sets 1 at 0x2002c70c, abort sets 7 at 0x2002c764), i.e. **a tune in progress**;
- `0x20066720` is true: 0x20390405 != 0, **the CI-V 0x2A state** (set by 0x20066c14 from handler
  0x20010710);
- **0x20390400 bit 7**: the external [TUNER]-jack (AH-4) tune sequence, set by 0x20066424 (from
  0x20066454 / 0x20066474, which call 0x2001e720(1) to key the carrier), chosen by 0x2006626c through
  0x20390401 bit 7 (AH-4 detected), cleared at 0x200661b8, 0x20066498 (which sets bit 6 = done) and
  0x200662f8;
- 0x203903f1 bit 6 is clear (no writer found), or 0x203df1f8 != 0 (copied from DSP reply byte
  0x203906ef).

These are tuner and CI-V 0x2A conditions, not TX or scan, as an earlier reading guessed. The three tuner predicates also
force the mode nibbles of records 0 and 2 to CW (0x200621f8; INFERRED: the tune carrier). INFERRED:
0x2001e720, which the notes call `tuner_engage_gpio_toggle`, sets 0x203902d4 bits 4/1 and 0x203902d6
bits 5/4, so it looks like a TX-key request rather than a GPIO toggle.

**Model** (`fake_dsp.c`, `fm_noise_sample`), in the DSP's FM modes (0x22 byte 1 = 0x0b..0x0d)
only, so every other mode's C1 is unchanged: each C1 answer carries bits 27..26 = 2, byte 1 one
more than the last, byte 0 = 64·10^(−SNR/20) clamped to 0..64, SNR = the S-meter reading (C1
bits 25..16, rf.c's 8 per dB from −140 dBm) over a −127 dBm floor (rf.c's S0 point). That is
the emulator's choice: an FM discriminator's noise amplitude falls 1 dB per dB of SNR above
threshold; nobody has measured the real one. No signal (no source) = 64. One sample per C1
answer; steps settle in 0.1-0.4 guest s. Both answer paths (stock and dsp-raw=on) go
through `fake_dsp_next_word`, so both carry it.

`fm_noise_squelch_check.py` (1.42, -icount shift=1,sleep=off, both paths), FM FIL1 SQL 60:
no source closed (noise 0x7fcf), −60 dBm open (0x02ea), −122 dBm closed (0x47cf), source
stopped closed; SQL 0 open as the control. Before the model the strong-signal steps failed
(noise 0x428f throughout).

