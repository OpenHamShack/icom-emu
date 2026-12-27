# IC-9700 DV-DSP and FPGA images (scoping 22 Nov; decode run 25 Nov 2026)

What the IC331 content of the update files holds. First pass used open-source tools only;
the 25 Nov pass added the vendor toolchains now installed on the workstation — Quartus Lite 23.1 and
the TI C5500 CGT 4.4.1 (both via an ubuntu:22.04 container; see memory dsp-fpga-toolchains).
No Icom bytes here. Working files, scripts and decodes are private, in the 9700 worktree's
scratch/agents/{sigimg,fpgamem,dvdsp-dis55}/ (git-ignored).

## DV DSP (TI TMS320C5517, Icom's "DV DSP" on RSPI0)
- **Format:** TI C55x boot tables [confirmed: bt.py parses to the end marker]. Sizes count
  16-bit words, and load addresses are word addresses.
  - A second-stage loader at IC331 offset 0x0 (0x14b0 bytes) sets the PLL, loads at byte
    address 0xE000 and enters at 0xF256.
  - The main program at IC331 offset 0x10000 has 25 sections and enters at byte address
    0xA9AC; the reset vector agrees.
- **Strings:** the version pair ("3.62-000" in E1.50), default D-STAR repeater fields, and
  the loader's 0.00/0.01 placeholders. No UI text.
- **Disassembly:** done with TI's own **dis55 4.4.1** (C5500 CGT, on the workstation), via a
  big-endian-packed COFF route (asm55/lnk55 place each section at its real byte address, then
  `dis55 --all --hex --data_as_text`). All 25 sections of the 1.50 main image disassemble (byte
  0xC0..0x4DBCF). Cross-checked against the open XVilka/c55xde output: identical instruction
  boundaries (92.3% exact line-starts, the rest `||` second-halves, 0 unaligned) [confirmed].
  dis55 decodes all 10 bytes c55xde left as `.MY_BYTE` — they are C55x parallel-prefix opcodes
  (0x8A/0x8C/0x8D/0x88/0x16) the open tool lacks. dis55 also corrects a c55xde bug: `48 04` is
  RET and `48 05` is RETI, but c55xde decodes both as RETI (TI's tables are authoritative).
  Ghidra and capstone still have no C55x support. Our c55elf converter
  (machines/ic9700/tools/c55elf) produces an address-correct ELF32 (entry byte 0xA9AC) for
  navigation. Note: images.json section values are already **byte** addresses (mkimg wrote
  2*word); the word-vs-byte doubling applies to the raw boot table / bt.py, not images.json.
  Outputs: scratch/agents/dvdsp-dis55/.
- **Link protocol** [confirmed from both firmwares]:
  - SPI slave, 8-bit, idle 0xFF. The DSP raises a request GPIO to main (CPLD +0xa bit 1).
  - Frames are length, opcode, payload, 0xFF; the DSP dispatches on (len<<8)|op at 0x925F.
  - Main to DSP: 20 commands. Before init only 0x0300 is accepted; main's first frame is
    `03 00 01 ff`.
  - DSP to main: a 20-entry table at word 0xFE89. Every opcode in main's receive switch
    (0x2020C110) is there with the same length.
  - The full command and reply table is in the private dvdsp-link.txt. Basis for answering
    the link in hw/ic9700_dvdsp.c (bring-up.md gate 25).
- **AMBE:** two instances of one vocoder library at bytes 0x30000 and 0x3FBF0, unchanged
  from 1.02 to 1.50, with no DVSI string [inferred]. Not examined; licensed third-party
  code.

## FPGA (Cyclone V 5CEFA9F23I7)
- **Image:** IC331 offset 0x100000, about 8 MB, with the version tag at 0xFFFF8. It is a
  compressed .rbf **bit-reversed in every byte**. Reversed, it has a normal header.
- **Decoding:** the open-source Mistral project decodes 3.04, 3.25 and 3.27 with 0 unknowns
  (about 1.17M routes each) [confirmed].
- **3.25 to 3.27:** logic and routing are identical. Exactly 137 of the 816 M10K blocks
  changed (136 width-1 soft-CPU blocks + 1 other), 0 structural change [confirmed 25 Nov by
  direct M10K diff], consistent with a soft CPU's code updated. 3.04 to 3.25 is a full rebuild
  (459 M10K changed, 294 structural) [confirmed].
- **M10K layout — confirmed against Quartus (25 Nov):** five single-M10K reference ROMs (one
  per width, seeded content) were compiled with Quartus Lite 23.1 through the fpgamem harness,
  decoded with Mistral, and checked by verify_layout.py. Each fit exactly one M10K with the
  intended geometry. Mistral prints RAM row r, column i (0..39); storage is inverted
  (uninitialised blocks read as ones).
  - **Width 20: confirmed** — row = addr>>1, col = 4(b%10) + 2(b//10) + (addr&1), 0 bit errors
    (block 087.093 also decodes to an exact 512-point full-scale sine).
  - **Width 10: corrected** — the earlier guess was wrong; the real layout is the
    "swapped_address_lanes" variant (0 bit errors). The 28 initialised width-10 tables were
    decoded with the wrong order and should be re-decoded.
  - **Width 5: resolved** — no named candidate matched, but the general solver (solve_layout.py)
    recovers it with 0 bit errors: row = addr>>3; col is separable — 20*(addr&1) + 2*((addr>>1)&1)
    + 1*((addr>>2)&1) for the low address bits, plus 4,8,16-weighted data bits. The 15 width-5
    tables should be re-decoded with this mapping.
  - **Width 1: resolved** — row = addr>>5; the in-row order (addr_low -> physical column) is
    0,4,8,12,20,24,28,32, 2,6,10,14,22,26,30,34, 1,5,9,13,21,25,29,33, 3,7,11,15,23,27,31,35;
    used columns {0-15, 20-35} (0 bit errors).
  - **Width 40: resolved** by the general solver too (0 bit errors), though moot in practice —
    this design uses **no** width-40 M10K blocks.
  - **Width 2: moot** — there are 120 width-2 M10K blocks but **0 are initialised** in 3.27, so
    they hold no ROM tables (runtime RAM/FIFO, not coefficients); no Quartus compile is needed for
    them. Initialised blocks by width in 3.27: 224 x w1, 60 x w20, 28 x w10, 15 x w5, 0 x w2/w40.
- **Tables recovered** (about 90 unique, mostly in pairs, probably one per receiver):
  - [confirmed] sine 20-bit x 512, cosine 16-bit, 1023*sqrt(k/511), a linear ramp;
  - [inferred] log/exp curves, NCO ramps, a windowed-sinc FIR (025.023), and packed FIR
    coefficient banks (probably the IF filter sets).
  - 70 of the 90 are identical in 3.04 and 3.27.
- **A soft CPU** [inferred, probably Nios II]: exactly **224** width-1 dual-port initialised
  blocks (confirmed 25 Nov), i.e. 7 x 32-bit memory split one bit per block. FPGA versions
  pinned by M10K diff: 1.02-J = 3.04, 1.24-E = 3.25, 1.50-E = 3.27. With the width-1 order now
  resolved, extracting all 224 blocks for both versions shows 3.25->3.27 changed **136 of the
  224** blocks, and the change is **pervasive** (~8191 of 8192 word-addresses touched, ~24% of
  each changed block's bits) — a major soft-CPU code rewrite, not a filter/constant tweak
  [confirmed]. **Routing analysis of the real bitstream (25-30 Nov)** resolved the structure — the
  224 blocks are **TWO soft CPUs** on separate clock domains, not one 7 x 32 memory:
  - Each block is a **writable 32-bit RAM lane**: 12 routed ADDRA, a routed DATAAIN.0 (write) +
    WREN, and DATAAOUT.0 (read). **Port B is unrouted** (ADDRB and DATABIN have 0 routed inputs on
    all 224) [static analysis 2026-11-30]. (My earlier "shared 13-bit ADDRB bus" reading was wrong —
    it was the all-unrouted case collapsing to one net-name group, not a real shared port.)
  - **Grouping by write-enable gives 7 banks of 32** = **5 system-clock banks + 2 DSP-clock banks**
    [verified 30 Nov]: Port-A address back-traces to two FF sources splitting the blocks 160/64,
    and the two groups' clocks are CMUXHG.121.056.0 (system, the 160) and CMUXVG.058.000.2 (DSP,
    the 64). So it is 7 x 32 after all — two CPUs, 5x32 + 2x32 (write logic exists, e.g.
    M10K.025.072).
  - The 224 DATAAOUT.0 read outputs fan into **96 LAB/MLAB ALMs** = 32 per-bit bank muxes per CPU
    (OpenHamShack). **Lane (bit) numbering comes from the shared write-data (DATAAIN.0) sources** —
    blocks that share a write-data source are the same bit across the banks (observed: write-data
    sources cluster the system banks into groups of ~5). The softcpu de-interleaver takes a
    {set,bit} map, so the write-data lane map + the read-mux bank/polarity drop straight in.
  So the organisation is understood: two writable soft-CPU RAMs, 5-bank (system-clock) + 2-bank
  (DSP-clock).
- **Disassembled (30 Nov) — ISA is Nios II [confirmed].** Using OpenHamShack's lane map
  (lane-map-raw-storage.json, 224 {cpu,set,bit,inverted}) de-interleaved with the width-1 read
  layout and disassembled with nios2-elf-objdump, both cores give clean, coherent Nios II (function
  prologues, call/ret, ldw/stw stack frames). The de-interleave reproduces OHS's word-sanity counts
  exactly (system set2: 142 ret / 47 nop), confirming the bit order. Bank roles: **system CPU** code
  = sets 0/1/2, data = sets 3/4; **DSP CPU** code = set 0, data = set 2. No Nios II `custom`
  instructions; IRQ handlers (rdctl/wrctl/eret) sit in system set2 (41) and dsp set0 (37). The
  system CPU references a **0x81xx_0000 MMIO window** heavily (its mailbox/IQ register space).
- **Bases calibrated (30 Nov, cross-checked by OHS 607):** system CPU code base **0x01000000**,
  banks contiguous in order set0/set1/set2 (0x1000000/0x1008000/0x1010000); reset vector 0x01000000
  (-> crt0 0x01000244, sp=0x01040000, gp=0x01020000); exception vector 0x01000020. DSP CPU code base
  **0x00120000**. Validated by nios2-run executing ~44k instructions with no bus fault from crt0
  (a wrong base/order faults at once); it diverges past that on uninitialised-data placement, so the
  dynamic MMIO/IRQ trace (and the mailbox-vs-IQ register identities) waits on the data-bank
  calibration and/or OHS 607's netlist I/O mapping.
- **3.25 -> 3.27 at the instruction level [corrected 30 Nov]:** NOT a rewrite —
  it is a **tiny targeted change plus relink**. 3.27 deletes one 3-instruction call (3.25
  0x010081dc..e7, a call to 0x01007ca8 with argument 3) inside the per-receiver TX/RX transition
  function 0x01007e24 (reached from the +0x738 poller); everything after it shifts down 12 bytes and
  is relinked (1019 call/jump relocations, 510 address constructions, 141 pointers, 0 unexplained
  diffs). The raw word counts (banks 1/2 "7997/8120 differ") were numerically right but **inflated by
  the shift** — verified here: before the cut only 342 words differ, and after it 3.27[i] == 3.25[i+3]
  for 14979/16262 words, the rest being relocations. The DSP core is byte-identical (0 words). So the
  FPGA 1.07->1.08 update was a one-call deletion in the system TX/RX path, not a rewrite, and not a
  DSP or filter change (the 103 coefficient tables were already shown unchanged). (Lesson: apply the
  shift-aware diff, as the container-format notes warned, before reading word counts as "rewrite".)
  Private outputs: private/ic9700/re/softcpu-disasm/ (FINDINGS.md).
  Trace/decode scripts: scratch (trace_softcpu.py, trace_addr.py, verify_twocpu.py, deint_softcpu.py).
  Full findings: OpenHamShack internal firmware research notes
- **Next:** (1) the soft-CPU disassembly is now a deeper RE task than a simple de-interleave (see
  above): trace the full port-A address buses from the two FF sources, identify the CPU core and
  its read datapath through the 96 ALMs, and only then assemble words for nios2 disassembly and
  the 3.25-vs-3.27 instruction diff; (2) re-decode the width-10 and width-5
  tables with the corrected/solved layouts (the general solver now pins every width); (3) extract
  the FIR coefficient banks and run them through firfit (machines/ic9700/tools/firfit) to label
  the IF/DSP filter stages.
  Quartus Lite 23.1 and the TI C5500 CGT are installed on the workstation (both via an ubuntu:22.04
  container). Work files: scratch/agents/{fpgamem,sigimg,dvdsp-dis55}/.

## Other
- An "ICOM2000" block at IC331 0x3FFFC (0xA915C bytes): an index of offset/length pairs,
  then high-entropy data. Probably compressed speech clips [inferred]. Unchanged across
  releases.
