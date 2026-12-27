# 01 Boot, memory map and RTOS (IC-9700 main CPU, E1.50 and SQ6EMM v14)

Study of everything that runs before Icom's application code and the operating system it runs
on: the 64 KiB bootstrap in serial flash (stock and SQ6EMM's), the main image's reset path and
C runtime, the linker layout and memory map, the RTX kernel and every thread, queue, semaphore,
pool and timer it hosts, the two system ticks, the idle loop, and the C library.

Tags: **[C]** confirmed by reading the code and/or by the emulator (a 10 MiB RAM dump of a
running E1.50 at the main screen, 16.7 s after boot, `scratch/agents/lang/ramA1.bin`, which
matches the E1.50 code byte for byte); **[I]** inferred; **[U]** unknown.
Addresses are run addresses: bootstrap stage 0 at its XIP address 0x18000000, loader at
0x20004000, main image at 0x20005000. Private machine-readable output:
`private/ic9700/re/01-boot-rtos.json` (421 functions, 249 data items after the verifier removed 61 exact duplicates).

## 1. Overview

```
power-on reset (boot mode: serial flash, XIP at 0x18000000)
 └─ stage 0 @0x18000000  (in flash, ARM, ~300 bytes)            [C]
     PL310 power ctrl, FRQCR/FRQCR2, SYSCR3, caches+MMU off, SVC sp=0x2080C000
     copy loader 0x890 B (v14: 0xF00 B) flash 0x18004000 -> RAM 0x20004000, jump 0x20004808
 └─ loader @0x20004808  (RAM, ARM)                                [C]
     flat MMU + caches on, SPIBSC0 pins/timing, flash QUAD bit, quad-I/O XIP (cmd 0xEB)
     choose slot (marker at flash 0xFF0000), LZSS-decode main to 0x20005000
     VBAR=0x20005000, clean D$, MMU/caches off, bx 0x20005000
 └─ main reset_handler @0x20005060                                 [C]
     caches off, mode stacks, bsc_bus_init (external bus + SDRAM), mmu_build_tables,
     reset_wait_p4_11, gic_init, __main: scatter-load, osKernelInitialize,
     osThreadCreate(main), osKernelStart
 └─ RTX (CMSIS-RTOS v1 RTX for Cortex-A, Thumb-2)                  [C]
     os_main_thread @0x20106E98: IRQ table <- PendSV (SGI0) + OS tick (OSTM0, ID 134),
     SVC #1 -> MMU + L1 + L2 caches on, then app_main @0x200843F4
 └─ app_main: loop { power_cycle_hw_init; radio_session }          [C]/[I]
     4 kHz MTU2 ch3 tick kicks the main loop and polls audio/network
```

Headline findings:
- The SDRAM and external bus are set up by the **main image** (0x200FFEE0..0x200FFFA0, called
  first thing from the reset handler), not by the bootstrap as bring-up gate 1 says. The
  stock bootstrap touches only CPG, PL310, SYSCR3, SPIBSC0 and port 9 (v14's loader also reads
  WRCSR and port 1 and writes the flash marker). [C]
- The OS is **CMSIS-RTOS RTX v4 for Cortex-A**, configured for 55 tasks, 1 ms tick on
  **OSTM0** (GIC 134), round-robin 5 ticks, privileged threads, no stack checking. Icom changed
  the priority encoding: a thread's priority is a byte 0..253 (RTX priority = byte+1), not the
  7-level CMSIS enum. [C]
- "The radio's tick is MTU2 ch3" (handover) is the **application** tick: MTU2 ch3 compare A
  every 8000 counts (250 us = 4 kHz if P0phi = 32 MHz, which is what the firmware assumes). Its
  ISR signals the main thread and **polls the audio DMA blocks and the network**. The RTX
  kernel tick is separate (OSTM0, 1 ms). [C]
- 30 threads + idle were alive in the dump (31 of 55, matching ICAP SYSINFO). 52 static thread
  definitions exist plus main and the timer thread; the rest (RS-BA1, DV gateway) start on
  demand. [C]
- MMU and caches are off for the whole of scatter-load and kernel start; they are switched on
  by the first thread through a user SVC (#1). [C]
- All interrupts and SVCs run on the **SVC stack, top 0x2080C000, inherited from the
  bootstrap** and never set by the main image. The L2 page table for 0x20800000-0x208FFFFF sits
  at 0x2080B400-0x2080B7FF, directly under it: 2 KiB of headroom. In the 16.7 s dump the stack
  had used only about 0x104 bytes (deepest written word 0x2080BEFC); the non-zero words lower down
  are the bootstrap loader's LZSS ring, not stack (section 7.4, corrected by the verifier).
  [C] layout and depth, [I] risk.
- The idle thread uses `dsb; sev; wfe; wfe` forever, never WFI or standby. Power-off standby
  is a separate path in the application (gate 4). [C]
- Data and prefetch aborts and undefined instructions **spin forever with no logging**,
  except lazy VFP enable (undef) and the synchronous-parity-error fault statuses FS 0x19, 0x1C,
  0x1E (aborts), which return and retry; the chip has no running watchdog in normal operation; the WDT is
  used only as a deliberate reset. [C]
- v14 leaves the startup, kernel, configuration and thread table byte-identical. Its loader
  replaces the stock slot selection (POWER-hold and fallback, flips the marker itself), and it
  stores 0x5ADC bytes of extra code/data in the free gap 0x2040A334-0x2040FE10 that the stock
  linker layout leaves between the .data load image and .data. [C]

## 2. Serial flash layout seen by the boot code

| Flash offset | XIP address | Content | Tag |
|---|---|---|---|
| 0x000000 | 0x18000000 | stage 0: vectors + reset code (0x000-0x137) | [C] |
| 0x004000 | 0x18004000 | loader, copied to 0x20004000 (stock 0x890 B, v14 0xF00 B) | [C] |
| 0x004F00 | 0x18004F00 | 16-byte tag `SX3913 V0.10-000` (same text as the slot-B marker) | [C] |
| 0x010000 | 0x18010000 | slot A: `csz`, `osz`, main LZSS, then graphics pack header + LZSS | [C] |
| 0x800000 | 0x18800000 | slot B, same layout | [C] |
| 0xFF0000 | 0x18FF0000 | slot marker: `SX3913 V0.10-000` = slot B, anything else = slot A | [C] |

The rest of sector 0 is erased (0xFF). Stage 0 runs in place from flash; everything after
runs from on-chip RAM. The bootstrap+loader sector is byte-identical in all 31 official
releases (firmware-versions-diff.md). [C]

## 3. Stage 0 (flash 0x18000000)

| Addr | Name | What it does | Tag |
|---|---|---|---|
| 0x18000000 | vectors | 8 x `ldr pc,[pc,#..]`. The SVC slot's literal is mis-assigned: it loads PC = 0xEAFFFFFE (a `b .` opcode used as an address), so an SVC here would prefetch-abort. Never taken. | [C] |
| 0x1800003C | boot_set_vbar_xip | VBAR = 0x18000000 | [C] |
| 0x1800004C | boot_copy_loader | word copy 0x890 bytes (v14: 0xF00) 0x18004000 -> 0x20004000 | [C] |
| 0x1800008C | boot_reset | see below | [C] |
| 0x18000114..0x1800012C | boot_exc_hang | `b .` for every exception | [C] |
| 0x18000130 | boot_jump_loader | `ldr pc,=0x20004808` | [C] |

boot_reset, in order [C]:
1. 0x3FFFFF80 (PL310 power control) = 1: standby_mode_en.
2. CPG FRQCR (0xFCFE0010) = 0x5035, FRQCR2 (0xFCFE0014) = 0x0001. IFC=00, so I-clock = PLL/1;
   bits 14..12 set the CKIO output behaviour. The exact meaning of 0x5035 versus Renesas's usual
   0x1035 (bit 14) is [I]. The PLL ratio is fixed by the mode pins, not programmed.
3. SYSCR3 (0xFCFE0408) = 0x0F: write-enable on-chip data-retention RAM pages 0-3.
4. SCTLR: clear V, I, C, Z, M. MMU and caches off, vectors at VBAR.
5. VBAR = 0x18000000, **SVC-mode sp = 0x2080C000**, copy loader, jump 0x20004808.

No BSC, SDRAM, GPIO (except P9 in the loader), clock-divider or watchdog setup happens here. [C]

## 4. Loader (RAM 0x20004000), stock

Call graph of `ld_main` (0x20004808) [C]:
```
ld_main
 ├─ ld_mmu_cache_on 0x200047E0
 │   ├─ ld_mmu_build_table 0x200046FC  (ld_mmu_fill_sections x5, TTBR0, DACR)
 │   ├─ ld_tlb_invalidate_all, ld_icache_invalidate_all, ld_dcache_invalidate_all, ld_bp_invalidate_all
 │   └─ ld_enable_mmu, ld_enable_caches, ld_enable_branch_pred
 ├─ poll CMNSR.TEND (ld_reg_field_read)
 ├─ ld_spibsc0_pins 0x200040AC          P9_2..P9_7 -> SPIBSC0 (alt fn 2)
 ├─ ld_spibsc0_common_cfg 0x20004168    CMNCR, SSLDR, SPBCR=0x200, CKDLY=0xA508, SPODLY=0xA5006363
 ├─ ld_spibsc0_enter_spi_mode 0x200041CC
 ├─ ld_flash_quad_enable 0x20004278     RDCR; if !QUAD: WREN, WRR SR=0x00 CR=0x02
 ├─ ld_spibsc0_xip_quad_cfg 0x20004400  0xEB quad I/O read, 24-bit addr, 6 dummy, burst cache
 ├─ ld_select_and_load_slot 0x200045B8  (v14: ld14_select_and_load_slot 0x20004890)
 │   └─ ld_lzss_decode 0x200044A0 -> 0x20005000, length = osz
 ├─ ld_set_vbar_main 0x2000487C          VBAR = 0x20005000
 ├─ ld_dcache_clean_all 0x200046F4
 ├─ SCTLR: clear I, C, M, Z; dsb; isb
 └─ bx 0x20005000  (main vector 0 -> reset_handler 0x20005060)
```

The loader's own MMU table (at 0x20000000, 16 KiB) [C]:

| VA = PA | Size | Attributes |
|---|---|---|
| 0x18000000 | 64 MiB | normal, outer+inner write-back write-allocate (TEX=101 B=1), **read-only** (APX=1) |
| 0x20000000 | 10 MiB | normal WBWA, read/write |
| 0x3FE00000 | 1 MiB | strongly ordered, XN (SPIBSC/BSC/PL310 registers) |
| 0xFCF00000 | 49 MiB | strongly ordered, XN (peripherals to 0xFFFFFFFF) |
| everything else | | fault (SDRAM is not mapped yet) |

TTBR0 = 0x20000009, DACR = 1 (domain 0 client), SCTLR.AFE = 1. Caching XIP flash is what
makes the LZSS decode fast. The table is thrown away: the main image rebuilds its own in the
same place.

The flash is a Spansion S25FL127S. The loader sets the configuration register's QUAD bit only
when it is clear, so on a radio that has booted once it is a read-only step. That matters for a
dump-and-reflash: the loader never touches the status register's protection bits. [C]

Slot selection, stock: compare 16 bytes at 0x18FF0000 with the string at 0x200047B0. Equal
means slot B (0x18800000), otherwise slot A (0x18010000). Decode `[slot+4]` bytes of output
from `slot+8`. No check of the slot's contents, no GPIO, no reset-cause test, no fallback. [C]

LZSS format: Okumura LZSS, 4096-byte ring initialised to **0x00** (not spaces), r = 0xFEE,
F = 18, THRESHOLD = 2, flag byte LSB first, match = 12-bit position + 4-bit length+2. [C]

## 5. Loader, SQ6EMM v14 (bootstrap differs only at 0x88-0x89, 0x4840-0x4842, 0x4890-0x4E67)

The copy length changes to 0xF00 and the call at 0x20004840 goes to
`ld14_select_and_load_slot` (0x20004890) instead of 0x200045B8. Everything else is the stock
loader. [C]

```
ld14_select_and_load_slot
 ├─ save PMCR/PMCNTENSET, ld14_pmu_cycle_counter_on        (CPU cycle counter as a timer)
 ├─ sel = ld14_marker_is_slot_b ? B : A ; other = the other slot
 ├─ held = ld14_power_key_held
 │     WRCSR.WOVF set (last reset was the watchdog) -> treat as not held
 │     else PIBC1.5 on, settle 0x300 cycles, require PPR1.5 low for 300 x 0x3A9800 cycles
 ├─ if !held && ld14_slot_check(sel)            -> boot sel
 ├─ else if ld14_slot_check(other)              -> flip marker, boot other
 │      sel==B: ld14_set_marker_slot_a (erase 0xFF0000)
 │      sel==A: ld14_set_marker_slot_b (erase, program 16-byte marker)
 ├─ else                                        -> boot sel anyway
 ├─ restore PMU state
 └─ ld_lzss_decode(0x20005000, slot+8, [slot+4])
```
[C]. Details:
- **POWER = P1_5, active low**, the same pin the main image uses (bring-up gate 3). It has to be
  held for 300 x 3,840,000 = 1.15e9 CPU cycles: about 2.9-3.0 s at 384-400 MHz [I: depends on
  the CPU clock, see section 9]. The early return on WOVF stops an update's own watchdog reset
  from being read as "hold POWER".
- `ld14_slot_check` (0x20004A78) is purely structural: 0 < csz <= 0x3DFFF0,
  0x1000 <= osz <= 0x40B000, a graphics-pack header at slot+8+csz with
  0 < csz2 <= 0x3DFFF0-csz and 0 < osz2 <= 0x1000000, and both LZSS streams must produce their
  stated output length within csz-7..csz input bytes (`ld14_lzss_measure` 0x20004B60, which
  walks the stream without writing). No CRC or MD5. [C]
- Marker flip uses manual SPI mode: WREN, SE (0xD8) at 0xFF0000 and, for B, PP (0x02) of the 16
  marker bytes. The busy-wait timeout is 0xB71B0000 cycles (about 7.7 s); on timeout it sends
  CLSR (0x30) and waits again. It then re-enters XIP, flushes the SPIBSC read cache, cleans and
  invalidates D$ by set/way and by MVA at 0x18FF0000. [C]
- PMU counter use is self-contained (state saved and restored), and the main image never reads
  the PMU, so it leaves nothing behind. [C]

## 6. Main image startup

### 6.1 Vector table and handlers (0x20005000)

| Vector | Target | Name | Tag |
|---|---|---|---|
| reset | 0x20005060 | reset_handler | [C] |
| undef | 0x200050E0 | undef_handler -> c_undef_handler 0x20106FE8 (lazy VFP enable, else spin) | [C] |
| SVC | 0x200056B4 | svc_handler (RTX) | [C] |
| prefetch abort | 0x20005154 | pabt_handler -> c_pabt_handler 0x20106F54 (spin; FS 0x19/0x1C/0x1E return and retry) | [C] |
| data abort | 0x2000518C | dabt_handler -> c_dabt_handler 0x20106EC0 (spin; FS 0x19/0x1C/0x1E return and retry) | [C] |
| reserved | 0x200051C8 | `b .` | [C] |
| IRQ | 0x200051CC | irq_handler (CMSIS/RTX) | [C] |
| FIQ | 0x2000528C | `b .` (FIQ unused, stack size 0) | [C] |

At 0x20005040 a 32-byte ID block follows the vectors: a 16-character token (`JEBA88IP…`) and
`SX3913 V5.43-E00`. The .dat decoder reads its version from here. [C]

### 6.2 Reset path

```
reset_handler 0x20005060
 ├─ SCTLR: clear I, C, Z
 ├─ stacks from 0x207F1740 down: UND 0x100, ABT 0x100, FIQ 0, IRQ 0x100, SYS (top 0x207F1440)
 │   (SVC sp is NOT set: it stays at 0x2080C000 from the bootstrap)
 ├─ bsc_bus_init 0x200FFFA4             external-bus pin mux; CMNCR=0x101B; TOENR=0
 │   ├─ bsc_cs1_cfg 0x200FFEE0          CS1BCR=0x14890C00 CS1WCR=0x000401C1  (0x04000000, FPGA)
 │   ├─ bsc_cs2_cfg 0x200FFF00          CS2BCR=0x12490A00 CS2WCR=0x140       (0x08000000, CPLD)
 │   └─ bsc_cs3_sdram_init 0x200FFF20   CS3BCR=0x4C00 CS3WCR=0x2492 SDCR=0x808
 │                                      RTCOR=0xFA RTCNT=0 RTCSR=0x08, mode write @0x3FFFE040,
 │                                      then 6 words to 0xFCFE1A10..0xFCFE1A24 [U what]
 ├─ mmu_build_tables 0x201066F0         L1 @0x20000000, L2 @0x2080B400; TTBR0/DACR only
 ├─ reset_wait_p4_11 0x2006C430         wait P4_11 high, at most 0x0155CC00 OSTM1 counts (0.7 s @32 MHz)
 ├─ gic_init 0x20106E94 -> gic_enable 0x20106054 (gic_dist_init 0x20105E50, gic_cpuif_init 0x20105FF4)
 └─ __main 0x200052A4                   SYS sp = 0x207F1440
     ├─ __scatterload 0x200052CC        (Thumb) table 0x20005310..0x2000535F
     ├─ osKernelInitialize 0x202E5AAC
     ├─ osThreadCreate(&os_thread_def_main 0x20410A74, NULL)
     ├─ osKernelStart 0x202E5ADC
     └─ b .
os_main_thread 0x20106E98 (first thread, RTX prio 244)
 ├─ irq_handler_register(0,   pendsv_handler 0x20005954)
 ├─ irq_handler_register(134, os_tick_handler 0x200059B8)
 ├─ svc #1  -> mmu_caches_enable 0x20106DBC
 │            TLBIALL, ICIALLU, D$ invalidate, BPIALL, SCTLR M+AFE, I+C, Z,
 │            PL310: if CACHE_ID != 0 -> invalidate all ways, enable
 └─ b app_main 0x200843F4
```
[C]. The order matters for an emulator: SDRAM must answer before scatter-load (it zeroes
0x0C2675BC-0x0C5B2FA4), and nothing runs with the MMU on until the first thread.

The SDRAM numbers agree with each other: with B-clock = CKIO = 128 MHz (P0phi 32 MHz),
RTCSR CKS=CKIO/4 and RTCOR=250 give a 7.8 us refresh interval (64 ms / 8192). [I]

### 6.3 Scatter-load table (0x20005310, 5 entries of {load, exec, size, handler}) [C]

| Load | Exec | Size | Handler | Region |
|---|---|---|---|---|
| 0x20408970 | 0x20410000 | 0x19C4 | copy 0x200052F0 | .data (RW) |
| (0x2040A334) | 0x204119C4 | 0x3DFD7C | zero 0x20005300 | .bss to 0x207F1740 (includes heap and mode stacks) |
| | 0x2080C000 | 0x42C | zero | non-cacheable: Ethernet descriptors |
| | 0x2080D000 | 0x1A0080 | zero | non-cacheable: DMA buffers, to 0x209AD080 |
| | 0x0C2675BC | 0x34B9E8 | zero | SDRAM after the graphics pack, to 0x0C5B2FA4 |

There is no C++ constructor table and no `__rt_entry`/`main` in the ARM library sense: the
reset path calls `__main`, which goes straight to RTX. [C]

### 6.4 app_main and the power cycle

```
app_main 0x200843F4  (runs in os_main_thread)
 ├─ main_tid = osThreadGetId() -> 0x204103E8
 ├─ clear 0x20410667 (first_session_done), 0x20410668, 0x204103A1
 ├─ 0x2023ABD8  one-time init (creates most threads)                [I]
 └─ loop:
     ├─ 0x2041066A = 0
     ├─ power_cycle_hw_init 0x200EC61C
     │    main_loop_kick_reset, ostm1_freerun_start, DMAC enable (0xE8200300/0x700),
     │    systick_mtu3_init 0x20005D80, 0x20005E28, 0x20006114
     │    first time only: memcmp(0x18FF0000, marker) -> running slot; font/bitmap
     │    base pointers into boot_info 0x204107F0; 0x20036B60; 0x201D5DA8
     ├─ radio_session 0x2006B70C     power key, standby, reset-cause (WRCSR), init, run
     └─ 0x20410667 = 1
```
[C] for the structure; what each callee does belongs to other subsystems. The main loop is
paced by `osSignalWait` on signal 1, which the 4 kHz tick sets (section 8.2).

`boot_info` 0x204107F0: +0 u8 tick flag, +1 u8 running-from-slot-A, +4 font base
(0x18400000 slot A / 0x18BF0000 slot B), +8 its first word (length), +0xC second resource base
(0x187F0000 / 0x18FE0000), +0x10 its length. So the main app knows its slot only from the marker,
the same way the loader does. [C]

### 6.5 Reset and power control primitives

| Addr | Name | Role | Tag |
|---|---|---|---|
| 0x20068478 | system_reset_wdt | save I bit, WRCSR=0x5A5F (RSTE), WTCNT=0x5AFE (count 0xFE), WTCSR=0xA55F then 0xA57F (TME, CKS=7), spin until reset. Callers 0x20068504, 0x20068BD0 (inside the power-off path), 0x2006C038, 0x200B90E4. | [C] |
| 0x20068420 | system_reset_wdt_ram_wp | (verifier correction: the entry is 0x20068420; 0x20068440 is mid-function.) Saves I like system_reset_wdt, then writes 0xEF to SYSCR2 (0xFCFE0404) and reads it back before the same WDT sequence. Only caller 0x20068BD4 in the power-off path, taken when a state byte == 2 (otherwise 0x20068BD0 calls system_reset_wdt). Clearing one SYSCR2 write-enable bit presumably write-protects a RAM page across the reset [I] | [C] code, [I] purpose |
| 0x2006B738 | (in radio_session) | reads WRCSR and passes the low byte (WOVF) to 0x200E197C, the "came back from a watchdog reset" decision behind auto power-on after an update | [C] |
| 0x20100288 | sdram_enter_self_refresh | SDCR.RFSH+RMODE: SDRAM keeps its contents through standby | [C] |
| 0x2010029C | sdram_exit_self_refresh | RTCNT=RTCOR-1, SDCR auto-refresh | [C] |
| 0x20069800.. | (power-on resume) | FRQCR |= 0x3000 (CKOEN), bus_pins_power_on 0x20100954, cpld_regs_reset 0x20100C5C | [C] |

Among literal-pool users of 0xFCFE0000 only these two routines write WTCSR, so the watchdog
probably never runs in normal operation [I]. If so, a hung task or a fault loop never resets the
radio by itself [I].

## 7. Memory map

### 7.1 MMU as running (live L1 table from the dump; built by mmu_build_tables) [C]

| VA = PA | Size | Mapping | What is there |
|---|---|---|---|
| 0x00000000 | 64 MiB | fault | CS0 unused |
| 0x04000000 | 128 MiB | device (TEX=010), XN | CS1 0x04000000 (FPGA window, e.g. 0x04000738), CS2 0x08000000 (CPLD) |
| 0x0C000000 | 64 MiB | normal WBWA, XN, RW | CS3 SDRAM, 8 MiB populated (IC102) |
| 0x10000000 | 128 MiB | fault | |
| 0x18000000 | 64 MiB | normal WBWA, executable, **read-only** | SPI flash XIP (SPIBSC0) |
| 0x1C000000 | 64 MiB | fault | |
| 0x20000000 | 8 MiB | normal WBWA, executable, RW | on-chip RAM pages |
| 0x20800000 | 1 MiB | L2 table 0x2080B400 | 0x20800000-0x2080BFFF small pages WBWA executable; 0x2080C000-0x208FFFFF **non-cacheable** (TEX=100), XN |
| 0x20900000 | 1 MiB | normal non-cacheable, XN | top MiB of on-chip RAM |
| 0x20A00000 | | fault | |
| 0x3FE00000 | 2 MiB | device, XN | SPIBSC0/1, BSC 0x3FFFC000, PL310 0x3FFFF000 |
| 0xE8000000 | 34 MiB | device, XN | peripherals (DMAC, GIC, ETHER, SCIF, ...) |
| 0xFCF00000 | 49 MiB | device, XN | peripherals (CPG, GPIO, OSTM, MTU2, ...) |

Descriptor templates are built at run time into 0x20410A38..0x20410A6C. `mmu_xip_remap_uncached`
(0x201069B4) and `mmu_xip_remap_cached` (0x20106A44) rewrite the 64 MiB flash entry with
another template and flush L1/L2. They are presumably used around flash programming (the
updater and settings) [I].

### 7.2 Linker layout of the main image (E1.50)

| Range | Content | Tag |
|---|---|---|
| 0x20000000-0x20003FFF | L1 translation table | [C] |
| 0x20004000-0x2000488F | loader (dead after boot; v14 to 0x20004EFF) | [C] |
| 0x20004890-0x20004FFF | unused | [I] |
| 0x20005000-0x202E74FF | code: ARM, with Thumb-2 islands (libc, RTX, image/font libraries 0x202A8000-0x202D9000) | [C]/[I] boundary |
| 0x202E7500-0x204088F7 | read-only data (thread defs 0x20308364, RTX_Conf 0x20313800, menus, strings, tables) | [C] |
| 0x204088F8-0x2040896F | RZA_IO_RegWrite/Read_8/16/32 (linked last) | [C] |
| 0x20408970-0x2040A333 | .data load image (end of main.bin) | [C] |
| 0x2040A334-0x2040FFFF | **unused gap**, 0x5CCC bytes, never written by scatter-load; v14 code+data at 0x2040A334-0x2040FE10 | [C] |
| 0x20410000-0x204119C3 | .data | [C] |
| 0x204119C4-0x2072B343 | .bss: application, RTX pools, IRQ table | [C] |
| 0x2072B344-0x207F133F | heap (microlib), 0xC5FFC bytes, 790 KiB | [C] |
| 0x207F1340-0x207F173F | SYS (initial, for __main), IRQ, ABT, UND stacks, 0x100 each; FIQ 0 | [C] |
| 0x207F1740-0x207FFFFF | unused in stock (v14 ICAPRT.BIN loads at 0x207F1800) | [C]/[I] |
| 0x20800000-0x2080BFFF | not in any section: SVC/IRQ stack grows down from 0x2080C000; L2 table at 0x2080B400-0x2080B7FF; bootstrap leftovers below | [C] |
| 0x2080C000-0x2080C42B | non-cacheable .bss: 16 TX + 50 RX Ethernet descriptors | [C] |
| 0x2080D000-0x209AD07F | non-cacheable .bss: DMA buffers | [C] |
| 0x209AD080-0x209FFFFF | unused in stock (v14 ICAP 8 kHz ring at 0x209EB000) | [I] |
| 0x0C000000-0x0C2675BB | graphics pack, decoded by the main app | [C] |
| 0x0C2675BC-0x0C5B2FA3 | SDRAM .bss (frame buffers etc.) | [C] |
| 0x0C5B2FA4-0x0C7FFFFF | unused | [I] |

### 7.3 RTX memory inside .bss [C]

| Address | Size | Object |
|---|---|---|
| 0x204B80D4 | 0x20 | timer service mailbox (4 entries) |
| 0x204B80F4 | 0xB38 | mp_tcb: 55 TCBs of 0x34 + 12-byte box header |
| 0x204B8C30 | 0x330 | mp_stk: exactly one default 0x320 stack (used by the idle thread) |
| 0x204B8F60 | 0x3B8E8 | os_stack_mem: every thread's private stack, first-fit (`rt_alloc_mem`) |
| 0x204F4848 | 0x84 | os_psq: ISR post-service FIFO, 16 entries |
| 0x204F48CC | 0xDC | os_active_TCB[55] |
| 0x204F49A8 | 0x92C | IRQTable[587] |
| 0x206A01DC | 0x18 | os_rdy (list head) |
| 0x206A01F4 | 0x18 | os_dly (list head) |
| 0x206A020C | 0x34 | os_idle_TCB |
| 0x20411884..0x20411920 | | IRQ/scheduler globals (section 8.4) |

### 7.4 Stacks

| Stack | Top | Size | Users | Tag |
|---|---|---|---|---|
| SVC | 0x2080C000 | ~2 KiB before the L2 table | every IRQ handler (the IRQ entry switches to SVC), RTX SVCs, PendSV/tick switches | [C] |
| IRQ | 0x207F1540 | 0x100 | only SRS frames: the handler moves to SVC at once | [C] |
| ABT / UND | 0x207F1640 / 0x207F1740 | 0x100 | fault entry (then spin) | [C] |
| FIQ | 0x207F1540 | 0 | unused | [C] |
| SYS (boot) | 0x207F1440 | 0x100 | __main until osKernelStart | [C] |
| threads | os_stack_mem | per def | SYS mode, 8-byte aligned, magic 0xE25A2EA5 at the lowest word | [C] |

Live SVC-stack depth (dump at 16.7 s), **corrected by the verifier**: the loader's
`ld_lzss_decode` runs on this same stack (entered with SP 0x2080BFF8, frame 0x1040, ring at
sp+0x2C), so its 4 KiB ring sits at 0x2080AFC8-0x2080BFC7 and stays in RAM. Rebuilding the
ring from the last 4096 bytes of main.bin (position p at ring index (0xFEE+p) & 0xFFF) matches
the dump word for word everywhere in 0x2080AFC8-0x2080BEF8 outside the L2 table. The first
word that differs is 0x2080BEFC, so the SVC stack had been used to about 0x104 bytes (260 B)
in that run, not 1.6 KiB. The non-zero words at 0x2080B800-0x2080B81B and 0x2080B978-0x2080B9F3
are ring residue (the L2 table ends at 0x2080B7FF), as are those at 0x2080B1B8-0x2080B3B4.
A word the stack overwrote with the same value the ring held is invisible to this test, so the
depth is a lower bound, but frames deeper than 0x104 bytes would have had to leave every word
unchanged. Headroom above the L2 table is about 1.8 KiB at that point. [C]

### 7.5 Heap (ARM microlib)

`malloc` 0x202E46E8 seeds the free list lazily: one block [0x2072B344, 0x207F1340) with an
8-byte-rounded size, head pointer 0x204119AC, flag 0x204119B0. First-fit split in
`_malloc_first_fit` 0x202E596C; `free` 0x202E2608 coalesces with both neighbours; `realloc`
0x202E5FC4. Not thread-safe: no lock around the list [C]. Callers are few (6 + 9 + 1:
FreeType/text renderer, MemAlloc helpers) [C]. Dump: 96 free fragments totalling 0x42FF8 bytes
of 0xC5FFC after 16.7 s [C].

## 8. The RTOS

### 8.1 Identity and configuration

Keil/ARM **CMSIS-RTOS RTX v4 for Cortex-A** (RTX_CA: `HAL_CA.c`, `rt_CMSIS.c`, `rt_*.c`,
`RTX_Conf_CA.c`). It is identified by the SVC/PendSV/tick handlers, `os_tsk.run/new`, the
`rt_*` call structure, the 0xE25A2EA5 stack magic, `IRQNestLevel/IRQCount/IRQTable` and the
CMSIS error codes (0x80, 0x81, 0x82, 0x86, 0xC1...). There are no RTX strings in the image.
Kernel code is Thumb-2 at 0x202E5900-0x202E7500; the asm HAL is ARM at 0x200056B4-0x20005A38;
the configuration hooks are ARM at 0x20106D4C-0x20106DB0. [C]

`RTX_Conf` constants at 0x20313800 [C]:

| Addr | Value | Meaning |
|---|---|---|
| 0x203137FC | 0xE8201000 | GIC distributor base (used for SGI and priorities) |
| 0x20313800 | 0xE8202000 | GIC CPU-interface base (PMR, EOIR) |
| 0x20313804 | 55 | os_maxtaskrun (OS_TASKCNT) |
| 0x20313808 | 0x00370320 | os_stackinfo: STKINIT=0, STKCHECK=0, PRIVCNT=55, default stack 0x320 |
| 0x2031380C | 0x00010005 | os_rrobin: round-robin on, 5-tick slice |
| 0x20313810 | 1 | os_flags: OS_RUNPRIV, threads stay in SYS mode |
| 0x20313814 / 0x20313818 | 0x10002 / 0x4004A | two packed u16 pairs, no references [U] |
| 0x2031381C | 1000 | os_clockrate: tick = 1000 us |
| 0x20313820 | 0 | os_timernum (legacy user timers) |
| 0x20313824 | 0xB38 | mp_tcb_size |
| 0x20313828 | 0x330 | mp_stk_size |
| 0x2031382C | 0x3B8E8 | os_stack_sz |
| 0x20313830 | 16 | os_fifo_size (ISR queue) |
| 0x20313834 | {0x202E5F9D, 0xFB, 1, 0x320} | os_thread_def_osTimerThread |
| 0x20313844 | {4, 0x204B80D4} | os_messageQ_def_osTimerMessageQ |
| 0x2031384C | u16 0 | mp_tmr_size |

**Icom's priority change** [C]: `svcThreadCreate` (0x202E7280) reads the thread definition's
priority as an unsigned byte, rejects values above 0xFD, and passes `byte+1` to
`rt_tsk_create`. `svcThreadSetPriority` accepts bytes below 0xFE. Stock RTX accepts
osPriorityIdle..osPriorityRealtime (-3..+3) and maps them to 1..7. So Icom's osPriority is a
0..253 scale, and it is used: definitions range from 42 to 250 (RTX 43..251). The idle thread
is 0, the timer thread 252.

### 8.2 The two ticks

| | RTX kernel tick | Application tick |
|---|---|---|
| Timer | OSTM0 (0xFCFEC000), GIC 134 | MTU2 ch3 compare A (0xFCFF0200), GIC 154 (TGI3A) |
| Set up by | os_tick_init 0x20106D60 (from rt_sys_start at osKernelStart) | systick_mtu3_init 0x20005D80 (every power cycle) |
| Mode | interval, CMP = 32000 | free-running TCNT, TGRA += 8000 in the ISR |
| Period | 1 ms at P0phi = 32 MHz | 250 us (4 kHz) at P0phi = 32 MHz |
| GIC priority | lowest-1 (0xF0 effective), set by rt_sys_start | 0x18 |
| Handler | os_tick_handler 0x200059B8 -> rt_systick | systick_mtu3_isr 0x20005C74 |

[C] for everything except the absolute periods, which assume P0phi = 32 MHz. The firmware
assumes that itself: `ostm1_elapsed_us` (0x20005B40) converts microseconds with the double
constant 32,000,000.0 at 0x20005D50, and os_clockrate says 1000 us per 32000 OSTM0 counts.

systick_mtu3_isr, every 250 us [C]:
```
TSR_3.TGFA = 0
main_loop_kick 0x200EC5D0       0x2041066F++, osSignalSet(main_tid, 1)
every 2nd tick (0x20410006 bit0 clear): 0x200EC728, 0x201050E8
if 0x2041067A: 0x201FCD60 (network)        else 0x204AEE94.+0x18 = 0
if 0x204107C0: audio pumps 0x200E6D60, 0x200E6F10, 0x200E7110, 0x200E721C,
                           0x200E73D4, 0x200E74BC, 0x200E7584, 0x200E7698
every 10th tick (counter 0x20410008 % 10 == 0): 0x20200C84 (RS-BA1)
0x200D40E8
TGRA_3 += 8000
```
So the "ISR 0x200E7110" in CUSTOM-FW.md that pushes 36-frame audio blocks is a **polled pump
called from the 4 kHz timer interrupt**, not a DMA interrupt handler. It runs on the SVC stack
with IRQs enabled, so higher-priority interrupts can nest. [C]

### 8.3 Interrupt, SVC and context-switch machinery

- **irq_handler** 0x200051CC [C]: subtract 4 from LR, SRSDB to the SVC stack, `cps #0x13`, push
  r0-r3/r12, 8-byte align, IRQNestLevel++, read GICC_IAR. Spurious ID 0 workaround: if
  IAR==0 and GICD_ISACTIVER0 bit 0 is clear, rewrite GICD_IPRIORITYR0 and skip. Otherwise, if
  id < IRQCount and IRQTable[id] != NULL, call it with IRQs **enabled** (nesting by GIC
  priority), then cpsid, write GICC_EOIR, IRQNestLevel--, RFE.
- **SGI 0 = PendSV.** `rt_psh_req` (0x202E6760) writes 0x00010000 to GICD_SGIR (SGI 0 to CPU0)
  unless the kernel is locked, in which case it sets os_psh_flag. `rt_sys_init` gives SGI 0 the
  lowest implemented priority (write 0xFF, read back, minus 1) and enables it. pendsv_handler
  (0x20005954) drops the IRQ frame, EOIs, runs `rt_pop_req` and joins the SVC switch code. [C]
- **SVC** 0x200056B4 [C]: SVC 0 calls the function in r12 (the `svcXxx` that the CMSIS wrapper
  loaded); SVC n>0 indexes the user table at 0x202E23B8 (count 1: SVC 1 = mmu_caches_enable).
  Kernel entry calls `rt_tsk_lock`; exit compares os_tsk.run with os_tsk.new and switches.
- **Context switch** [C]: saves r4-r11, r12, SYS-mode LR/SP, SPSR. If CPACR shows VFP on
  (CP10/11 = 0xF), it also saves FPSCR and **D0-D31** and sets TCB.stack_frame bit 2.
  CONTEXTIDR = task_id << 8, a debug aid that also sets the ASID; see
  scratch/agents/perf/contextidr-asid-only.patch for its QEMU cost. On restore, VFP access is
  enabled only if the incoming frame has VFP state. The first VFP instruction in a thread
  without VFP state traps to undef, and `c_undef_handler` enables VFP and retries.
- **Kernel lock** `rt_tsk_lock` 0x202E6E14 [C]: save GICC_PMR in 0x20411910, set PMR =
  (0xFF readback) - 1, which masks the tick and PendSV (both at the lowest priority) but no
  other interrupt; os_lock = 1. `rt_tsk_unlock` 0x202E6EEC restores PMR and raises any
  deferred SGI 0. The dump shows saved PMR = 0xF8: the GIC implements 5 priority bits.
- **ISR API**: osSignalSet, osSemaphoreRelease and osMessagePut work from interrupts. They
  queue {object, value} pairs in os_psq (16 entries; overflow -> os_error(2)) and raise SGI 0.
  `__get_isr_mode` 0x202E25D8 decides: USR/SYS = thread, SVC with IRQNestLevel == 0 = thread,
  anything else = ISR. [C]
- **Idle** `os_idle_demon` 0x20106D4C: `dsb; sev; wfe; wfe; b`. SEV makes the first WFE return at
  once and the second sleeps until an interrupt. No WFI, no clock gating. [C]
- **Errors**: `os_error` 0x20106DAC spins forever (reached from the psq overflow, code 2, and
  mailbox overflow, code 3, via the veneer 0x202E24E0). `rt_stk_check` is empty. [C]

### 8.4 Kernel data structures

TCB (0x34 bytes, pool mp_tcb) [C]:

| Off | Type | Field |
|---|---|---|
| 0x00 | u8 | cb_type (0 = TCB) |
| 0x01 | u8 | state: 0 INACTIVE, 1 READY, 2 RUNNING, 3 WAIT_DLY, 4 WAIT_ITV, 5 WAIT_OR, 6 WAIT_AND, 7 WAIT_SEM, 8 WAIT_MBX, 9 WAIT_MUT |
| 0x02 | u8 | prio |
| 0x03 | u8 | task_id (1..55; 0xFF = idle) |
| 0x04 / 0x08 | TCB* | p_lnk / p_rlnk (ready or wait list) |
| 0x0C / 0x10 | TCB* | p_dlnk / p_blnk (delay list) |
| 0x14 / 0x16 | u16 | delta_time / interval_time |
| 0x18 / 0x1A | u16 | events / waits (16 signal flags) |
| 0x1C | void** | msg (mailbox receive slot; initial argument) |
| 0x20 | MUCB* | p_mlnk (owned mutexes, none used by Icom code) |
| 0x24 | u8 | prio_base |
| 0x25 | u8 | stack_frame (bit1/bit2: VFP-D16/D32 saved) |
| 0x26 | u16 | priv_stack (thread stack size) |
| 0x28 | u32 | tsk_stack (saved SP) |
| 0x2C | u32* | stack (base, magic at [0]) |
| 0x30 | FUNCP | ptask (entry) |

Saved frame above tsk_stack: [VFP: D16-D31, D0-D15, FPSCR+pad], r4-r11, r0-r3, r12, LR_usr,
PC, CPSR. Initial CPSR = 0x4000001F (SYS, Z set) or +T for a Thumb entry; R0 = argument;
return address = osThreadExit 0x202E5E4C. [C]

Mailbox (MCB): u8 cb_type=1, u8 state, u8 isr_st, TCB* p_lnk, u16 first, u16 last,
u16 count, u16 size, then void* msg[size]. Semaphore (SCB): u8 cb_type=2, u16 tokens at +2,
TCB* p_lnk at +4. CMSIS timer CB: next, u8 state (1 stopped, 2 running), u8 type (0 one-shot,
1 periodic), u16 tcnt at +8, u16 icnt at +0xA, u32 arg at +0xC, osTimerDef* at +0x10.
os_psq: u8 first, u8 last, u8 count, u8 size, then size x {u32 id, u32 arg}. [C]

Scheduler globals [C]:

| Addr | Name |
|---|---|
| 0x20411884 | os_pendsv_flag (u8, cleared on SGI 0) [I name] |
| 0x20411888 | IRQNestLevel |
| 0x2041188C / 0x2041188D | os_initialized / os_running |
| 0x20411890 | CMSIS timer list head |
| 0x20411910..13 | saved PMR, sched lock (tested by the SVC exit) [I], os_lock, os_psh_flag |
| 0x20411914 | os_tick_irqn = 134 |
| 0x20411918 / 0x2041191C | os_tsk.run / os_tsk.new |
| 0x20411920 | os_time (ms) |
| 0x20411988 | os_robin {task, u16 time, u16 tout=5} |
| 0x20410A8C | IRQCount = 587 |

### 8.5 Kernel and API functions

All [C]; full list with prototypes in the JSON.
- CMSIS API (Thumb): osDelay 0x202E5A90, osKernelInitialize 0x202E5AAC, osKernelStart
  0x202E5ADC, osMessageCreate 0x202E5B18, osMessageGet 0x202E5B5C, osMessagePut 0x202E5BB0,
  osPoolAlloc 0x202E5BE0, osPoolCAlloc 0x202E5C08, osPoolCreate 0x202E5C30, osPoolFree
  0x202E5C78, osSemaphoreCreate 0x202E5C9C, osSemaphoreDelete 0x202E5CE8, osSemaphoreRelease
  0x202E5D0C, osSemaphoreWait 0x202E5D54, osSignalClear 0x202E5D78, osSignalSet 0x202E5DA0,
  osSignalWait 0x202E5DE4, osThreadCreate 0x202E5E08, osThreadExit 0x202E5E4C, osThreadGetId
  0x202E5E6C, osThreadSetPriority 0x202E5E8C, osThreadTerminate 0x202E5EB4, osTimerCall
  0x202E5ED0, osTimerCreate 0x202E5EE0, osTimerStop 0x202E5F34, osTimerStart 0x202E5F58,
  osTimerDelete 0x202E5F80, osTimerThread 0x202E5F9C. **No mutex, mail-queue, osWait or
  osKernelSysTick API is linked.**
- SVC side: svcDelay 0x202E6FC4, svcKernelInitialize 0x202E6FD8, svcKernelStart 0x202E7048,
  svcMessageCreate/Get/Put 0x202E7088/70AC/70E6, svcPoolCreate 0x202E711C, svcSemaphore
  Create/Delete/Release/Wait 0x202E7146/716A/7184/71AC, svcSignalClear/Set/Wait
  0x202E71E2/7206/722C, svcThreadCreate/GetId/SetPriority/Terminate 0x202E7280/72E8/7304/7330,
  svcTimerCall/Create/Stop/Start/Delete 0x202E7368/7380/73B8/73E0/7428, svcPoolAlloc/Free
  0x202E744C/746C, sysTimerTick 0x202E7480, sysTimerInsert/Remove 0x202E6BEC/6C24.
- ISR side: isrMessagePut 0x202E59BC, isr_evt_set 0x202E59E8, isr_mbx_receive 0x202E5A10,
  isr_mbx_send 0x202E5A60, isr_sem_send 0x202E5A6E.
- Core: rt_alloc_box 0x202E6030, rt_alloc_mem 0x202E604A, rt_block 0x202E6088, rt_chk_robin
  0x202E60C0, rt_clr_box 0x202E6108, rt_dec_dly 0x202E611C, rt_dispatch 0x202E618C,
  rt_dly_wait 0x202E61D0, rt_evt_clr/psh/set/wait 0x202E61D8/61F4/6244/62A0, rt_free_box
  0x202E62DC, rt_free_mem 0x202E62FC, rt_get_first 0x202E6324, rt_id2obj 0x202E634C,
  rt_init_context 0x202E6354, rt_init_mem 0x202E639C, rt_init_robin 0x202E63B8, rt_init_stack
  0x202E63D0, rt_mbx_check/init/psh/send/wait 0x202E6448/6450/646C/655C/65F4, rt_ms2tick
  0x202E66A4, rt_pop_req 0x202E66E4, rt_psh_req 0x202E6760, rt_psq_enq 0x202E6784, rt_put_dly
  0x202E67DC, rt_put_prio 0x202E6824, rt_put_rdy_first 0x202E685C, rt_resort_prio 0x202E6870,
  rt_ret_regs/val/val2 0x202E68A4/68C0/68CC, rt_rmv_dly 0x202E68DC, rt_rmv_list 0x202E6904,
  rt_sem_delete/init/psh/send/wait 0x202E6934/6994/69A0/69D8/6A08, rt_switch_req 0x202E6A4C,
  rt_sys_init 0x202E6A5C, rt_sys_start 0x202E6B40, rt_systick 0x202E6B98, rt_tid2ptcb
  0x202E6BD8, rt_tsk_create 0x202E6C60, rt_tsk_delete 0x202E6CD0, rt_tsk_lock 0x202E6E14,
  rt_tsk_prio 0x202E6E60, rt_tsk_self 0x202E6EDC, rt_tsk_unlock 0x202E6EEC, _init_box 0x202E4AB8.
- HAL (ARM): os_idle_demon 0x20106D4C, os_tick_init 0x20106D60, os_tick_val 0x20106D94,
  os_tick_ovf 0x20106DA0, os_tick_irqack 0x20106DA8 (empty), os_error 0x20106DAC, rt_stk_check
  0x20106DB0 (empty), __set_SP_usr 0x20005A14, __set_mode_usr 0x20005A30, __get_SP_usr
  0x20005660, __get_isr_mode 0x202E25D8.

Call counts across the image [C]: osDelay 85, osThreadCreate 54, osThreadTerminate 51,
osSemaphoreCreate 43, osSemaphoreWait 38, osSemaphoreRelease 23, osSignalWait 22, osSignalSet 21,
osMessageGet 19, osMessagePut 16, osPoolAlloc 15, osPoolFree 13, osSignalClear 13,
osMessageCreate 12, osTimerDelete 11, osTimerStart 10, osPoolCreate 9, osTimerCreate 8,
osTimerStop 7, osThreadGetId 6.

### 8.6 Threads

Every static thread definition (`osThreadDef {pthread, u8 prio, instances, stacksize}`, table at
0x20308364, 0x10 apart, plus main and timer), sorted by RTX priority, joined with the live state
from the 16.7 s RAM dump. The "peak use" column is a lower bound: the zeroed stack below the
deepest non-zero word, since RTX does not pre-fill stacks. Names are provisional; subsystem
docs (10-network for RS-BA1 and Ethernet) own the real ones. [C] for addresses, priorities,
sizes, create sites and live state; [I] for names.

| RTX prio | thread def | entry | name (provisional) | stack | created at | live id / state / stack top / peak use (16.7 s dump) |
|---|---|---|---|---|---|---|
| 252 | `0x20313834` | `0x202e5f9c` | osTimerThread | 0x320 | svcKernelInitialize | id 1, prio 252, WAIT_MBX, stk 0x204b8f68, ~0x58 |
| 251 | `0x20308364` | `0x201fcd88` | task_net_251 | 0x400 | 0x201fcde8 | id 13, prio 251, WAIT_SEM, stk 0x204c36e8, ~0x58 |
| 244 | `0x20410a74` | `0x20106e98` | os_main_thread | 0x800 | __main 0x200052b8 | id 2, prio 244, WAIT_AND, stk 0x204b9290, ~0x220 |
| 239 | `0x20308384` | `0x201fcca4` | task_net_239 | 0x800 | 0x201fcc34 | id 14, prio 239, WAIT_SEM, stk 0x204c3af0, ~0x80 |
| 234 | `0x20308374` | `0x2011afc0` | task_2011afc0_234 | 0x1800 | 0x2006b118 | id 4, prio 238, WAIT_SEM, stk 0x204bbaa0, ~0x4e4 |
| 226 | `0x20308394` | `0x201fc550` | task_net_link_226 | 0x800 | 0x201fc234 | id 12, prio 226, WAIT_DLY, stk 0x204c2ee0, ~0x60 |
| 224 | `0x203083a4` | `0x201d9bcc` | task_201d9bcc_224 | 0x800 | 0x201d9adc | id 21, prio 224, WAIT_DLY, stk 0x204cb728, ~0x70 |
| 224 | `0x203083b4` | `0x201fd8f8` | task_net_224_big | 0x8000 | 0x201fce8c | id 22, prio 224, WAIT_AND, stk 0x204cbf30, ~0x150 |
| 224 | `0x203083c4` | `0x201fac28` | task_ether_tx_224 | 0x1400 | 0x201fa978 | id 15, prio 224, WAIT_SEM, stk 0x204c42f8, ~0x118 |
| 224 | `0x203083d4` | `0x201fad70` | task_ether_rx_224 | 0x1400 | 0x201fa9bc | id 17, prio 224, WAIT_SEM, stk 0x204c6b08, ~0x160 |
| 224 | `0x203083e4` | `0x201fa264` | task_net_stack_224 | 0x1400 | 0x201fa9fc | id 18, prio 224, WAIT_AND, stk 0x204c7f10, ~0x88 |
| 214 | `0x203083f4` | `0x201f91b8` | task_net_214 | 0x2000 | 0x201f93bc | id 19, prio 214, WAIT_OR, stk 0x204c9318, ~0xb8 |
| 204 | `0x20308404` | `0x2020109c` | rsba1_tick | 0x2000 | 0x20200c68 | id 3, prio 204, WAIT_SEM, stk 0x204b9a98, ~0x70 |
| 199 | `0x20308414` | `0x20201890` | rsba1_server_start | 0x2000 | 0x20201820 | not running |
| 194 | `0x20308424` | `0x202022cc` | task_rsba1_194 | 0x2000 | 0x20201ebc | not running |
| 189 | `0x20308434` | `0x201fe194` | rsba1_stream_pkt_a | 0x2000 | 0x201fe004 | not running |
| 189 | `0x20308444` | `0x201fe6ec` | rsba1_stream_pkt_b | 0x2000 | 0x201fe48c | not running |
| 184 | `0x20308454` | `0x20200740` | task_rsba1_ctrl_184 | 0x2000 | 0x20200718 | not running |
| 184 | `0x20308464` | `0x20200900` | task_rsba1_184b | 0x2000 | 0x202008d8 | not running |
| 184 | `0x20308474` | `0x20202738` | task_rsba1_184c | 0x2000 | 0x20202710 | not running |
| 184 | `0x20308484` | `0x20202ab4` | rsba1_serial_stream | 0x2000 | 0x20202a8c | not running |
| 174 | `0x20308554` | `0x2023c2a4` | task_dv_gw_174a | 0x800 | 0x2023c5c0 | not running |
| 174 | `0x20308564` | `0x2023c690` | task_dv_gw_174b | 0x800 | 0x2023c1c4 | not running |
| 174 | `0x20308574` | `0x2023c7c0` | task_dv_gw_174c | 0x800 | 0x2023bcf0 | not running |
| 174 | `0x20308584` | `0x2023c7f0` | task_dv_gw_174d | 0x800 | 0x2023bca4 | not running |
| 174 | `0x20308594` | `0x2023c828` | task_dv_gw_174e | 0x800 | 0x2023bc58 | not running |
| 174 | `0x203085a4` | `0x2023c858` | task_dv_gw_174f | 0x800 | 0x2023bc0c | not running |
| 174 | `0x203085b4` | `0x2023c8d4` | task_dv_gw_174g | 0x800 | 0x2023bbc0 | not running |
| 174 | `0x203085c4` | `0x2023c934` | task_dv_gw_174h | 0x800 | 0x2023bb74 | not running |
| 174 | `0x203085d4` | `0x2023c9bc` | task_dv_gw_174i | 0x800 | 0x2023bb28 | not running |
| 174 | `0x20308604` | `0x202475b0` | task_dv_174k | 0x800 | 0x20247564 | not running |
| 174 | `0x20308614` | `0x20247a98` | task_dv_174l | 0x800 | 0x20247a38 | not running |
| 174 | `0x20308624` | `0x2023c904` | task_dv_gw_174j | 0x800 | 0x2023baa0 | not running |
| 174 | `0x20308634` | `0x202480b0` | task_dv_174m | 0x800 | 0x20248000 | not running |
| 169 | `0x203085e4` | `0x20246108` | task_dv_169a | 0x800 | 0x202460a0 | not running |
| 169 | `0x203085f4` | `0x20246b54` | task_dv_169b | 0x800 | 0x20246ad8 | not running |
| 164 | `0x20308494` | `0x2022f75c` | task_2022f75c_164 | 0x800 | 0x2022f4f8 | id 7, prio 164, WAIT_DLY, stk 0x204be6b8, ~0xec |
| 154 | `0x203084a4` | `0x20064e44` | task_20064e44_154 | 0x400 | 0x20064df0 | id 8, prio 154, WAIT_AND, stk 0x204beec0, ~0x60 |
| 154 | `0x203084b4` | `0x20064e84` | task_20064e84_154 | 0x400 | 0x20064e04 | id 9, prio 154, WAIT_AND, stk 0x204bf2c8, ~0x60 |
| 144 | `0x203084c4` | `0x20036c18` | task_20036c18_144 | 0x2000 | 0x20036e7c | id 30, prio 144, WAIT_MBX, stk 0x204d9770, ~0x70 |
| 124 | `0x203084d4` | `0x201d5b6c` | task_201d5b6c_124 | 0x1800 | 0x201d5900 | id 23, prio 124, WAIT_MBX, stk 0x204d3f38, ~0xc8 |
| 119 | `0x203084e4` | `0x200f9fe4` | task_audio_119a | 0x800 | 0x200fae2c | id 25, prio 119, WAIT_SEM, stk 0x204d6f48, ~0x88 |
| 119 | `0x203084f4` | `0x200fa1a0` | task_audio_119b | 0x800 | 0x200fae54 | id 26, prio 119, WAIT_SEM, stk 0x204d7750, ~0x88 |
| 119 | `0x20308504` | `0x200f8af4` | task_audio_119c | 0x800 | 0x200fae7c | id 27, prio 119, WAIT_SEM, stk 0x204d7f58, ~0x58 |
| 119 | `0x20308514` | `0x200faba4` | task_audio_119d | 0x800 | 0x200faea4 | id 28, prio 119, WAIT_SEM, stk 0x204d8760, ~0x70 |
| 114 | `0x20308524` | `0x20061eec` | task_20061eec_114 | 0x1800 | 0x20061ebc | id 24, prio 114, WAIT_SEM, stk 0x204d5740, ~0x50 |
| 109 | `0x20308534` | `0x200328a4` | task_200328a4_109 | 0x800 | 0x20032904 | id 29, prio 109, WAIT_DLY, stk 0x204d8f68, ~0x48 |
| 104 | `0x20308544` | `0x201f9a04` | task_net_104 | 0x1400 | 0x201fa9e4 | id 16, prio 104, WAIT_AND, stk 0x204c5700, ~0x78 |
| 54 | `0x20308644` | `0x2011241c` | task_2011241c_54 | 0x1000 | 0x20112464 | id 5, prio 54, WAIT_SEM, stk 0x204bd2a8, ~0x50 |
| 54 | `0x20308674` | `0x2024b388` | task_2024b388_54 | 0x1800 | 0x2024a7d4 | id 10, prio 54, WAIT_SEM, stk 0x204bf6d0, ~0x60 |
| 54 | `0x20308684` | `0x2024b7dc` | task_2024b7dc_54 | 0x1800 | 0x2024b53c | not running (row added by verifier) |
| 54 | `0x20308694` | `0x2024c6d4` | task_2024c6d4_54 | 0x2000 | 0x2024b880 | id 11, prio 54, WAIT_SEM, stk 0x204c0ed8, ~0x68 (row added by verifier) |
| 44 | `0x20308654` | `0x200568b8` | task_200568b8_44 | 0x400 | 0x200560a0 | id 6, prio 44, WAIT_SEM, stk 0x204be2b0, ~0x50 (row added by verifier) |
| 43 | `0x20308664` | `0x201fc8c0` | task_net_43 | 0x400 | 0x201fc8dc | id 20, prio 43, WAIT_DLY, stk 0x204cb320, ~0x74 (row added by verifier) |

Idle: os_idle_TCB 0x206A020C, task id 0xFF, priority 0, stack from mp_stk (0x204B8C40, 0x320),
running in the dump. [C]

Notes [C]:
- 30 threads + idle alive = 31; OS_TASKCNT is 55. 24 definitions were not running in the dump: 8 RS-BA1, 15 DV-gateway/repeater
  (prio 169/174) and 0x2024B7DC. They start with the LAN/DV features. One more
  path creates threads from a caller-supplied definition (`0x201818F4`: osThreadCreate(def->def,
  def) storing the id at def+8).
- Run-time priority changes exist: 0x2011AFC0 is defined at 234 and was running at 238.
- The Icom main loop runs at **RTX priority 244**, above all application threads except the
  timer thread (252), one network helper (251) and 0x201FCCA4 (239). Ethernet and Treck threads
  sit at 224; audio helpers at 119; the lowest application threads at 43/44/54.
- osThreadTerminate has 51 callers: many threads are short-lived (per session or connection).

### 8.7 Semaphores (`osSemaphoreDef` = pointer to a 2-word control block) [C]


| def | created at | count | id stored at |
|---|---|---|---|
| `0x202e9cf4` | `0x200262b0` | 1 | `0x204100ac` |
| `0x202ed978` | `0x20056084` | 1 | `0x20410248` |
| `0x202ef9a8` | `0x20061ea4` | 1 | `0x204102ac` |
| `0x20313310` | `0x200fae14` | 1 | `0x20410910` |
| `0x20313314` | `0x200fae3c` | 1 | (local/struct) |
| `0x20313318` | `0x200fae64` | 1 | (local/struct) |
| `0x20313320` | `0x200fae8c` | 1 | (local/struct) |
| `0x20313324` | `0x200faeb4` | 1 | (local/struct) |
| `0x2031331c` | `0x200faec4` | 1 | (local/struct) |
| `0x20313864` | `0x20107e04` | 1 | `0x20410a98` |
| (dynamic) | `0x20109230` | ? | (local/struct) |
| `0x2031a394` | `0x20112434` | 1 | `0x20410ac4` |
| `0x2031a398` | `0x20112448` | 1 | `0x20410ac8` |
| `0x2031ac54` | `0x2011abdc` | 0 | `0x20410b1c` |
| `0x2031ac58` | `0x2011ac2c` | 0 | `0x20410b20` |
| `0x2031ac5c` | `0x2011acc4` | 0 | `0x20410b24` |
| (dynamic) | `0x20180de0` | 1 | (local/struct) |
| (dynamic) | `0x201d49f0` | ? | (local/struct) |
| `0x203c6508` | `0x201d592c` | 1 | `0x20410f24` |
| `0x203c650c` | `0x201d593c` | 1 | `0x20410f28` |
| (dynamic) | `0x201e055c` | 0 | (local/struct) |
| `0x203c6844` | `0x201e0600` | 0 | (local/struct) |
| `0x203c73f8` | `0x201fb0d0` | 1 | `0x2041119c` |
| `0x203c7410` | `0x201fcdd8` | 1 | `0x20411204` |
| `0x203c7424` | `0x201fdff0` | 0 | `0x20411248` |
| `0x203c7428` | `0x201fe478` | 0 | `0x20411250` |
| `0x203c742c` | `0x20200704` | 0 | `0x20411268` |
| `0x203c7430` | `0x202008c4` | 0 | `0x20411270` |
| `0x203c7494` | `0x20200c18` | 0 | `0x204112c0` |
| `0x203c7498` | `0x20200c28` | 1 | `0x204112c4` |
| `0x203c749c` | `0x20200c38` | 1 | `0x204112c8` |
| `0x203c74a0` | `0x20200c48` | 1 | `0x204112cc` |
| `0x203c74a4` | `0x20200c58` | 0 | `0x204112d0` |
| `0x203c74a8` | `0x20200f54` | 1 | (local/struct) |
| `0x203c74ac` | `0x20200fa4` | 1 | (local/struct) |
| `0x203c74b0` | `0x20200ff4` | 1 | (local/struct) |
| `0x203c74b4` | `0x20201044` | 1 | (local/struct) |
| `0x203c74cc` | `0x20201810` | 0 | `0x204112e4` |
| `0x203c74d0` | `0x20201ea8` | 0 | `0x20411300` |
| `0x204112bc` | `0x202026fc` | ? | `0x20411304` |
| `0x203c74d8` | `0x20202a78` | 0 | `0x20411324` |

### 8.8 Message queues, memory pools and CMSIS timers [C]

Message queues (`osMessageQDef {queue_sz, pool}`): the timer service queue (4 entries,
0x204B80D4) plus:

| `0x203c9a34` | `0x2024a7c4` | 1 | `0x20411844` |
| `0x203c9a94` | `0x2024b870` | 1 | `0x20411860` |

| def | created at | queue_sz | pool | id stored at |
|---|---|---|---|---|
| `0x202ea844` | `0x20036e68` | 10 | `0x2042166c` | `0x20410134` |
| (dynamic) | `0x20180f5c` | ? | ? | ? |
| `0x203c6510` | `0x201d591c` | 50 | `0x205223a4` | `0x20410f2c` |
| `0x203c736c` | `0x201f9c84` | 2 | `0x20536c6c` | `0x204110ec` |
| `0x203c7374` | `0x201f9ca0` | 2 | `0x20536c84` | `0x204110f0` |
| `0x203c737c` | `0x201f9cbc` | 2 | `0x20536c9c` | `0x204110f4` |
| `0x203c73bc` | `0x201fa4c8` | 2 | `0x20557d90` | `0x20411144` |
| `0x203c73c4` | `0x201fa4e4` | 2 | `0x20557da8` | `0x20411148` |
| `0x203c73cc` | `0x201fa500` | 2 | `0x20557dc0` | `0x2041114c` |
| `0x203c772c` | `0x202073ec` | 2 | `0x20663eec` | `0x20411330` |

Memory pools (`osPoolDef {pool_sz, item_sz, pool}`), all in the Treck network stack and the
DV-gateway area:

| `0x203c90a8` | `0x2023b70c` | 8 | `0x2067c190` | `0x20411624` |
| `0x203c90b0` | `0x2023b728` | 2 | `0x2067c1c0` | `0x20411628` |

| def | created at | blocks | item size | storage | id stored at |
|---|---|---|---|---|---|
| `0x203c738c` | `0x201f9c68` | 0x800e | 0x1 | `0x20536cb4` | `0x2041110c` |
| `0x203c7398` | `0x201f9c74` | 0x414 | 0x1 | `0x20556cf8` | `0x20411110` |
| `0x203c73a4` | `0x201f9c90` | 0x1 | 0x8 | `0x20557d54` | `0x20411114` |
| `0x203c73b0` | `0x201f9cac` | 0x1 | 0x8 | `0x20557d68` | `0x20411118` |
| `0x203c73d4` | `0x201fa4b8` | 0x408 | 0x1 | `0x20557dd8` | `0x2041115c` |
| `0x203c73e0` | `0x201fa4d4` | 0x1 | 0x10 | `0x20558e04` | `0x20411160` |
| `0x203c73ec` | `0x201fa4f0` | 0x1 | 0x10 | `0x20558e20` | `0x20411164` |
| `0x203c90d0` | `0x2023b740` | 0xa | 0x6c | `0x2067c1d8` | `0x2041162c` |

CMSIS timers (`osTimerDef {ptimer, control block}`), all run by osTimerThread (prio 252):

| `0x203c90dc` | `0x2023b758` | 0x4 | 0x42 | `0x2067c61c` | `0x20411630` |

| def | created at | callback | control block | type | id stored at |
|---|---|---|---|---|---|
| `0x203c6518` | `0x201d5950` | `0x201d7df4` | `0x20522708` | periodic | `0x20410f30` |
| `0x203c7384` | `0x201f9d20` | `0x201f945c` | `0x20557d7c` | periodic | `0x2041111c` |
| `0x203c7414` | `0x201fce7c` | `0x201fd8d8` | `0x2057332c` | periodic | `0x20411214` |
| `0x203c90c0` | `0x2023b778` | `0x2023cc58` | `0x2067c738` | one-shot | `0x20411634` |
| `0x203c90c8` | `0x2023b798` | `0x2023cc9c` | `0x2067c74c` | one-shot | `0x20411638` |
| `0x203c90f0` | `0x2023def4` | `0x2023f4d4` | `0x2067c958` | one-shot | `0x204116a4` |
| `0x203c9128` | `0x2024292c` | `0x20244b0c` | `0x20681710` | periodic | `0x204117c8` |
| (dynamic) | `0x20248028` | ? | ? | ? | `0x20411830` |

### 8.9 Interrupt handlers installed (live IRQTable at 0x204F49A8, 64 entries) [C]

`irq_handler_register` (0x20106E40) is called from 146 sites (many register on power-up and
again on resume). The table below is what was installed in the dump. ID decodes come from the
RZ/A1H interrupt list and the hw/rza1 models: [I] unless marked.

| GIC ID | Handler | Source (decode) |
|---|---|---|
| 0 | 0x20005954 | SGI 0 = RTX PendSV [C] |
| 32 | 0x20021E88 | IRQ0 pin |
| 34 | 0x202E5788 | IRQ2 pin |
| 35 | 0x200684E8 | IRQ3 pin (power-off wake path, gate 4) |
| 37 | 0x20068920 | IRQ5 = POWER key (gate 5) [C] |
| 38 | 0x200687C4 | IRQ6 pin |
| 41, 42, 47, 48, 51, 54, 56 | 0x2006C4E8, 0x20103098, 0x2006C508, 0x201073E4, 0x20102660, 0x2020C20C, 0x20104528 | DMAC ch0, 1, 6, 7, 10 (port-10 waveform, gate 6), 13, 15 |
| 78 | 0x2010B878 | [U] |
| 130-133 | 0x20181AE8 | [U] (one handler for four IDs) |
| 134 | 0x200059B8 | OSTM0 = RTX tick [C] |
| 154 | 0x20005C74 | MTU2 TGI3A = 4 kHz app tick [C] |
| 156, 157 | 0x20021E08, 0x202E56A8 | MTU2 TGI3C, TGI3D |
| 159, 161 | 0x20104168, 0x200FC62C | MTU2 TGI4A, TGI4C |
| 189-194 | 0x2004F2C0, 0x2004F330, 0x2004F1F4, 0x2004F1A0, 0x2004F12C, 0x2004F3E4 | RIIC0 (EEPROM write queue) |
| 197-202 | 0x200CAC5C .. 0x200CAA90 | RIIC1 |
| 221-224 | 0x200208A4 (x3), 0x20020500 | SCIF0 |
| 225-228 | 0x20030D88 (x3), 0x20212728 | SCIF1 |
| 229-232 | 0x2001EFA4 (x3), 0x2001EB88 | SCIF2 |
| 235 | 0x201045C8 | [I] SCIF3 RXI by ID number only (registered at 0x201048D8; handler sits next to DMAC ch15's 0x20104528); row added by verifier |
| 237-240 | 0x2007B684 (x3), 0x2007B84C | SCIF4 = front CPU link (gate 11) |
| 241-244 | 0x20030968 (x3), 0x20030860 | SCIF5 |
| 247, 248 | 0x2022DA3C, 0x2022DAFC | SCIF6 RXI/TXI |
| 271 | 0x2020BD40 | [U] |
| 302-304 | 0x201073DC, 0x201073DC, 0x201073D4 | [U] (same module as DMAC ch7's handler 0x201073E4) |
| 359 | 0x201FB180 | ETHER EINT0 (10-network.md) |

## 9. Clocks

| Item | Value | Tag |
|---|---|---|
| FRQCR / FRQCR2 at boot | 0x5035 / 0x0001 | [C] |
| FRQCR on power-on resume | `|= 0x3000` (CKOEN) at 0x20069800 | [C] |
| P0phi assumed by firmware | 32 MHz (constant at 0x20005D50; OSTM0 CMP 32000 per 1 ms) | [C] value, [I] that it is real |
| Implied B-clock/CKIO | 128 MHz (SDRAM refresh 250 x CKIO/4 = 7.8 us) | [I] |
| Implied CPU clock | 384 MHz (x12 of P0phi with IFC=1/1) | [I] |
| Crystal | not found in svc.txt: X101 48 MHz is the USB clock. A 12.8 MHz EXTAL would give these numbers; clock mode 1 from the 48 MHz USB clock would give 360/30 MHz instead | [U] |

## 10. C library and compiler runtime

The C library is ARM **microlib** (armcc 5 `--library_type=microlib`): simple memmove (word
copy when both pointers are aligned, byte loop otherwise and for overlap; no unrolling),
shift-subtract division, first-fit heap with no locks, semihosting stdio. It sits in Thumb-2 at
0x202D9900-0x202DA6F4 and 0x202E24E0-0x202E5FC4, interleaved with the RTX kernel and a few ARM
objects (for example the interrupt handlers at 0x202E56A8 and 0x202E5788). The VFP math
library (fplib/mathlib, hard float) is at 0x202E2578-0x202E4954. [C] for the style, [I] for
the toolchain name.

| Function | Addr | Callers | Tag |
|---|---|---|---|
| __aeabi_uidivmod | 0x202D992C | 1038 | [C] |
| __aeabi_idivmod | 0x202D9958 | 261 | [C] |
| __aeabi_uldivmod / __aeabi_ldivmod | 0x202D9980 / 0x202D99E2 | 6 / 9 | [C] |
| __aeabi_llsl / __aeabi_llsr | 0x202DA04C / 0x202DA06A | | [C] |
| memmove (also used as memcpy) | 0x202D9B48 | 2162 | [C] |
| __aeabi_memset(dst,n,c) / __aeabi_memclr / memset | 0x202D9B90 / 0x202D9B9E / 0x202D9BA2 | 724 / 661 / | [C] |
| memcmp / memchr | 0x202D9C60 / 0x202D9C42 | 923 / 1 | [C] |
| strlen, strcpy, strncpy, strcat, strncat, strcmp, strncmp, strrchr, strstr | 0x202D9C18, 0x202D9CAC, 0x202D9C00, 0x202D9BBC, 0x202D9C7A, 0x202D9C26, 0x202D9CBE, 0x202D9CDC, 0x202D9BD4 | | [C] |
| strcasecmp / strncasecmp / tolower | 0x202D9CFC / 0x202D9D26 / 0x202DA08A | | [C] |
| strtol, atoi, atol, atof | 0x202DA1B8, 0x202D9FD0, 0x202D9FEA, 0x202E2DF0 | | [I] |
| rand / srand (LCG 1103515245, 12345, >>1; seed 0x204119A4) | 0x202D9B04 / 0x202D9B18 | | [C] |
| qsort, llabs | 0x202D9A5E, 0x202D9B28 | | [I]/[C] |
| setjmp / longjmp (libpng/libjpeg error handling) | 0x202DA004 / 0x202DA01E | 14 / 4 | [C] |
| malloc / free / realloc | 0x202E46E8 / 0x202E2608 / 0x202E5FC4 | 6 / 9 / 1 | [C] |
| printf (stdout 0x204119A8) | 0x202E250C | 111 | [C] |
| fprintf, sprintf, vsprintf | 0x202E24E8, 0x202E252C, 0x202E2554 | 1 / 12 / 1 | [I] |
| _printf_core, second engine, padding helpers | 0x202E4B0C, 0x202E4F1C, 0x202E5638/5666 | | [I] |
| float formatting, digit generation, soft dmul/ddiv | 0x202DAA3E, 0x202E4954, 0x202DA3C8/0x202DA4AC | | [I] |
| _ttywrch (semihosting SVC 0xAB, op 3) / fwrite | 0x202E5900 / 0x202E5948 | | [C] |
| __errno (0x204119B4), __set_errno | 0x202E25D0, 0x202E4948 | | [C] |
| sqrt / sqrtf (VSQRT + errno) | 0x202E6F20 / 0x202E6F86, 0x202E4190 | 22 (sqrtf) | [C] |
| __ARM_fpclassify / f | 0x202E2578 / 0x202E25A8 | | [I] |
| __ieee754_rem_pio2, __kernel_sin, __kernel_cos, __kernel_poly | 0x202E41D0, 0x202E44E0, 0x202E4638, 0x202E45B8 | | [I] |
| frexp, modf | 0x202E3490, 0x202E3878 | | [I] |
| float trig with range reduction (two entry points) | 0x202E2F4C (20), 0x202E400C (18) | | [I] |
| other float/double math, unidentified | 0x202E2668, 0x202E2880, 0x202E29A0, 0x202E2B98, 0x202E2E28, 0x202E2E98, 0x202E309C, 0x202E3288, 0x202E3378, 0x202E33EC, 0x202E3778, 0x202E3938, 0x202E3F58 | | [U] |
| mathlib error returns | 0x202E4738, 0x202E4760, 0x202E4778, 0x202E47D4 | | [I] |

**printf goes nowhere** [C]: `_ttywrch` issues the semihosting call `svc #0xAB` (from Thumb).
The RTX SVC handler takes 0xAB as a user SVC number, finds it above the table count (1), and
returns. The 111 printf calls are dead debug output on a real radio. An emulator could catch
SVC 0xAB to get a free debug console. [I for the last point]

Other runtime pieces: Renesas register helpers RZA_IO_RegWrite_8/16/32 0x204088F8/10/28 (65,
447 and 57 callers) and RegRead_8/16/32 0x20408940/50/60 [C]; CMSIS-style cache helpers
l1_dcache_op_all 0x20005384/0x20005454 [C]; PL310 helpers 0x20106C10-0x20106D24 [C]. Interworking
veneers (`add ip, pc, #1; bx ip`) precede each Thumb API function [C].

## 11. SQ6EMM v14 versus E1.50 in this subsystem

| Area | v14 | Tag |
|---|---|---|
| Stage 0 | copy length 0x890 -> 0xF00 (bytes 0x88-0x89) | [C] |
| Loader | new slot selection 0x20004890-0x20004E67 (section 5); call at 0x20004840 redirected; stock code otherwise unchanged; stock string at 0x200047B0 reused | [C] |
| Vectors, reset path, scatter table, RTX_Conf, kernel 0x202E5900-0x202E7500, thread-def table, libc | byte-identical | [C] |
| 0x2040A334-0x2040FE10 | **new**: 0x5ADC bytes of v14 code and data, appended to main.bin in the gap between the .data load image and .data. Scatter-load never touches it; the bootstrap loads it as part of the image. Data at 0x2040A340.. is zeroed by v14's own init (0x2040D9A4, hooked from 0x2006A0AC in the power-on path). 0x1F0 bytes of the gap are left. | [C] |
| 0x202F6AB8-0x202F84EC | 6,708 bytes (6.55 KiB) of stock read-only data (pointer/menu records) overwritten with v14 tables, the ICAP loader stub and hook trampolines | [C] region, [I] stock content |
| other changed ranges (verifier) | the stock-vs-v14 diff of main.bin also shows changed read-only data at 0x202F0208, 0x202F0308, 0x202FA1CC-0x202FA26E, 0x20306B14-0x20306B83, 0x203098B4, 0x20309BCC, 0x2030A094-0x2030A12B, 0x2030BEB8-0x2030D9FE (6,983 B) and 0x2030DA60-0x2030DFA2 (1,347 B), plus about 85 patched 3-4 byte code sites (mostly redirected `bl`) between 0x2000FA58 and 0x2017AC68. None is in this subsystem's code or tables (startup, scatter table, RTX_Conf, kernel, thread-def table 0x20308364-0x203086A3, libc). Owners: 13-v14-icap and the UI/settings docs | [C] ranges, [U] content |
| Settings-load hook | after `0x200428D0` (settings loader) at 0x2006A198, 0x2006A228, 0x2006B254, the stock call 0x20053B38 becomes 0x2040D96C = 0x20053B38 + 0x2040F350 (v14 extra settings) | [C] |
| Threads | no osThreadCreate, osThreadSetPriority or irq_handler_register call in the v14 additions to main.bin; the ICAP app thread ("lowest priority", CUSTOM-FW.md) must be created by the SD-loaded ICAPRT.BIN through hard-coded firmware addresses | [C] negative, [I] conclusion |
| RAM outside the stock layout | ICAPRT.BIN at 0x207F1800 (stock gap 0x207F1740-0x207FFFFF); 8 kHz ring at 0x209EB000 (stock-unused top of RAM). Neither collides with the SVC stack (0x2080B800-0x2080BFFF) | [I] from CUSTOM-FW.md addresses |

v14's slot logic plus `ld14_power_key_held`'s WOVF test interacts with the main image's
`system_reset_wdt`: the updater ends with a watchdog reset, so the next boot never looks at the
POWER key. That is deliberate and correct. [C]

## 12. Across official versions (all 31 main images)

| Versions | OS_TASKCNT | os_stackinfo | os_stack_sz | TCB pool | Thread defs incl. main + timer (approx.) | .data at | .data size | Stack top | Tag |
|---|---|---|---|---|---|---|---|---|---|
| 1.02-J .. 1.13 (E/J) | 45 | 0x2D0320 | 0x40898 | 0x930 | 44 | 0x20400000 | 0x1708-0x1710 | 0x207A9AC0-0x207A9C00 | [C] |
| 1.20 .. 1.32 | 50 | 0x320320 | 0x488C0 | 0xA34 | 49 | 0x20400000 | 0x17E4-0x1814 | 0x207F33A0-0x207F39A0 | [C] |
| 1.40-J .. 1.44-J | 57 | 0x390320 | 0x4B8F8 | 0xBA0 | 56 | 0x20410000 | 0x1980 | 0x207F5CE0-0x207FEEE0 | [C] |
| 1.50 E/J | 55 | 0x370320 | 0x3B8E8 | 0xB38 | 54 | 0x20410000 | 0x19C4 | 0x207F1740 | [C] |

Round-robin (5 ticks), os_flags (privileged), FIFO size (16) and the default stack (0x320) are
the same in every version [C]. OS_TASKCNT always equals the number of thread definitions + 1
[C, count heuristic]. 1.50 has two fewer definitions than 1.4x-J and shrank the thread-stack
heap by 64 KiB, which pays for its larger .bss/.data [I]. In 1.4x-J the stack top reached
0x207FEEE0, only 0x1120 below 0x20800000 [C]. The bootstrap+loader is identical in all 31
[C, firmware-versions-diff.md]. In every version the idle thread is the same
`dsb/sev/wfe/wfe` routine (located by byte pattern) [C].

## 13. Corrections to existing notes

- bring-up.md gate 1 says "The bootstrap programs the BSC". The bootstrap never touches the
  BSC. The main image's reset path does it (bsc_bus_init 0x200FFFA4 and helpers), before
  scatter-load zeroes SDRAM. The register values in gate 1 are right. [C]
- handover "The radio's tick is MTU2 ch3": that is Icom's 4 kHz application tick. The RTX
  scheduler tick is OSTM0, 1 ms, GIC 134. [C]
- CUSTOM-FW.md "ISR 0x200E7110": that routine is called from the MTU2 ch3 tick ISR, not
  from a DMA interrupt. [C]
- IC9700_FLASH_LAYOUT.md "loader … runs at 0x20004000" and "no automatic fallback" are
  correct for the stock loader. [C]

## 14. Things for the emulator

- The SVC-mode SP comes from the bootstrap. A machine that jumps straight into main.bin (no
  bootstrap) must set SVC sp = 0x2080C000 itself, or the first IRQ lands wherever SP was.
- Scatter-load zeroes 0x0C2675BC-0x0C5B2FA4, so SDRAM has to exist and answer before
  `__main`. The BSC register values are in section 6.2.
- Two independent timers must run: OSTM0 (RTX tick, ID 134, interval mode) and MTU2 ch3
  compare-A (ID 154). Nothing in the application progresses without the second: it is what
  wakes the main thread.
- The idle loop is `sev; wfe; wfe`. If QEMU treats WFE as a NOP, the host CPU spins at 100 %
  when the radio is idle. Implementing WFE as "wait for interrupt or event" halves that.
- `svc #0xAB` is the semihosting write-char used by printf; trapping it gives Icom's debug
  prints.

## 15. Open questions

1. Real P0phi/CPU clock: is EXTAL 12.8 MHz (P0phi 32 MHz, as the firmware assumes) or is the
   chip in clock mode 1 from the 48 MHz USB crystal? The CPU/EXTAL net in the service manual
   was not found. [U]
2. FRQCR = 0x5035 (bit 14 set) versus Renesas's usual 0x1035: the effect on CKIO output. [U]
3. What 0xFCFE1A10-0xFCFE1A24 are (written right after the SDRAM init: 0x0F000F0F,
   0x0F0F0F00, ...). Possibly bus-master arbitration/priority registers. [U]
4. RTX_Conf words 0x20313814 (0x10002) and 0x20313818 (0x4004A) have no references. [U]
5. Who uses `mmu_xip_remap_uncached/cached` (0x201069B4 / 0x20106A44), and with which
   attribute template (0x20410A58 vs 0x20410A44)? [U]
6. SVC-stack headroom: is there any path (nested IRQs at several GIC priorities during heavy
   LAN/audio load) that exceeds the ~2 KiB above the L2 table at 0x2080B400? The idle-screen
   dump used only ~0x104 bytes (verifier correction; the earlier 1.6 KiB figure was LZSS ring
   residue). Worth a watchpoint at 0x2080B800 in the emulator under load. [I]
7. Names and roles of most threads (0x2011AFC0, 0x20036C18, 0x201D5B6C, 0x20061EEC, 0x200568B8,
   0x2011241C, 0x2024B388, 0x2024C6D4, the four 0x200F8xxx-0x200FAxxx threads, the 0x2023C/0x20246
   families). Left to the subsystem docs. [U]
8. GIC IDs 78, 130-133, 271, 302-304: which peripherals. [U]
9. Exact identity of the unnamed VFP math functions in section 10 (by testing them in the
   emulator against libm). [U]
10. The second byte of the lock state (0x20411911), tested by the SVC exit before
    `rt_tsk_unlock`: who sets it? It is probably RTX's `os_lock`-style suspend flag, but no writer
    was found. [U]
11. Where ICAPRT.BIN's app thread is created, at what priority, and with which stack (v14 needs
    ICAPRT.BIN, which is not in this repo). [U]
12. The 16-character token at 0x20005040: its meaning, and whether the updater checks it. [U]

## Cross-references (belong to other subsystems)

- Power key, standby and power-on (0x20068364..0x20068D04, 0x2006B70C radio_session, IRQ3/5/6
  handlers, STBCR1 standby + WFI at 0x20068C18): power-management doc.
- Settings loader 0x200428D0 and v14's settings hook 0x2040F350: settings doc.
- 4 kHz tick consumers: audio pumps 0x200E6D60..0x200E7698 (audio doc), network tick
  0x201FCD60 and RS-BA1 tick 0x20200C84 (10-network), 0x200D40E8, 0x200EC728, 0x201050E8 (unknown owners).
- Ethernet descriptors in non-cacheable RAM at 0x2080C000 and Treck pools/queues (10-network).
- FPGA/CPLD bus windows CS1/CS2 (BSC values above): FPGA/CPLD doc.
- Front-CPU link on SCIF4 (IDs 237-240): front-panel doc.
- RIIC0 handlers 189-194 (EEPROM): settings/EEPROM doc.
- DMAC ch10 handler 0x20102660 (port-10 waveform): RF control doc.
- v14 ICAP loader stub and trampolines 0x202F6D90-0x202F75EC, hook at 0x200F5328: ICAP doc.

## Verification (skeptic pass)

An independent second agent re-derived the key claims from its own disassembly (capstone over
out/main.bin, out_v14/main.bin and both bootstrap.bin files), from the 16.7 s RAM dump
`scratch/agents/lang/ramA1.bin` (its code region 0x20005000-0x202E74FF is byte-identical to E1.50)
and from the 31 decoded images in `scratch/agents/fwdiff-a/parts/`. Scripts are in
`scratch/fwstudy/01-boot-rtos-verify/`. No emulator runs were needed.

Confirmed:
- **BSC/SDRAM set up by the main image, not the bootstrap.** reset_handler bl 0x200FFFA4;
  bsc_bus_init ends with bl 0x200FFEE0, bl 0x200FFF00 and a tail `b 0x200FFF20`. Literal and
  computed values: CS1BCR 0x14890C00 / CS1WCR 0x401C1, CS2BCR 0x12490A00 / CS2WCR 0x140,
  CS3BCR 0x4C00, CS3WCR 0x2492, SDCR 0x808, RTCOR 0xA55A00FA (=0xFA), RTCNT 0, RTCSR 8, mode
  write 0x3FFFE040, then 0xFCFE1A10.. writes. Neither bootstrap image holds any 0x3FFFC000
  literal; their peripheral literals are only PL310 0x3FFFFF80, SPIBSC0 0x3FEFA000, CPG
  0xFCFE0010/14/0408, GPIO 0xFCFE7000 (port 9 via offsets) and MMU section bases; v14 adds
  WRCSR, PIBC1, PPR1 by movw/movt. Bring-up gate 1's "bootstrap programs the BSC" is wrong. [C]
- **Stock loader** ld_main order, P9 bits 2-7, RDCR then WREN + WRR only when CR.QUAD clear,
  DRCMR cmd 0xEB, DRDMCR 6 dummy cycles 4-bit, marker compare 16 bytes at 0x18FF0000 against
  0x200047B0, slot A 0x18010000 / B 0x18800000, LZSS ring 0 for 0..0xFED, r=0xFEE, match length
  low4+3, decode `[slot+4]` bytes to 0x20005000, SCTLR I/C/M/Z off, `bx 0x20005000`. [C]
- **v14 loader**: bootstrap differs only at 0x88-0x89, 0x4840-0x4842, 0x4890-0x4E67. WRCSR bit 7
  test, PIBC1.5, PPR1.5 low for 300 x 0x3A9800 cycles, PMCR cycle counter saved/restored,
  structural slot check (limits 0x3DFFF0, 0x1000..0x40B000, 0x1000000, consumed in csz-7..csz),
  SE 0xD8 / PP 0x02 at 0xFF0000, timeout 0xB71B0000, CLSR 0x30. One detail added: after a
  marker flip the slot to boot is re-derived by re-reading the marker, so a failed flip boots
  the originally selected slot. [C]
- **RTX_Conf** words at 0x203137FC-0x2031384C exactly as tabled; svcThreadCreate `ldrb [def+4];
  cmp #0xFD; bhi fail; adds #1`; 52 static defs at 0x20308364-0x20308694, byte priorities
  42..250; os_thread_def_main {0x20106E98, 0xF3, 1, 0x800}; timer def byte 0xFB. [C]
- **Ticks**: os_tick_init clears STBCR5 bit 1, OSTM0 CMP 0x7D00, TT/CTL/TS, returns 0x86;
  rt_psh_req writes 0x10000 to GICD+0xF00 unless locked; os_main_thread registers 0x20005954
  on ID 0 and 0x200059B8 on ID 134, then `svc #1`. MTU2: ID 0x9A, priority 0x18, TGRA_3 +=
  0x1F40, TSR_3 TGFA cleared, main_loop_kick does osSignalSet(main_tid,1), and the audio,
  network, RS-BA1 (counter % 10) and every-2nd-tick calls are as listed. Double constants
  32e6 and 1e6 at 0x20005D50/0x20005D58. [C]
- **30 threads + idle** in the dump, os_time 16666, IRQCount 587, 64 IRQTable entries, saved
  PMR 0xF8. [C]
- **MMU/caches off until the first thread**: the only SCTLR writes are reset_handler (I/C/Z
  clear; M was already cleared by the loader), mmu_caches_enable 0x20106DBC and the VFP helper
  0x20107034; mmu_build_tables writes only TTBR0/DACR (and TLB/I-cache maintenance in the remap
  helpers). SVC table {1, 0x20106DBC}. [C]
- **SVC stack never set by main image**: the only `cps #0x13` in a full ARM sweep is
  0x200051D4; the six `msr cpsr_c, r1` restore a saved mode after a `cps #0x1F`; no `msr cpsr_c`
  immediate selects SVC. L2 table literal 0x2080B400 at 0x20106BF4; live L1 entry 0x2080B409. [C]
- **Live MMU map** decoded from the dump L1/L2: every row in section 7.1 matches (device
  TEX=010 XN; SDRAM TEX=101 B=1 XN; XIP TEX=101 APX=1; 0x2080C000+ small pages TEX=100 XN;
  0x20900000 section TEX=100 XN; fault elsewhere). The L1 entries also carry the NS bit. [C]
- **Idle** 0x20106D4C `dsb; sev; wfe; wfe; b`; os_error spins; WDT values 0x5A5F, 0x5AFE,
  0xA55F, 0xA57F at 0x20068478 with the four callers listed. [C]
- **Microlib pieces**: __aeabi_uidivmod shift-subtract (1032 ARM + Thumb callers), heap bounds
  0x2072B344/0x207F1340 and head/flag 0x204119AC/0x204119B0 from malloc's literals,
  `_ttywrch` `svc #0xAB` op 3, SVC handler skips numbers above the table count (1), printf has
  111 ARM callers. [C]
- **v14**: main.bin grows from 0x405334 to 0x40AE10 bytes, ending at 0x2040FE10; bl at
  0x2006A198/0x2006A228/0x2006B254 retargeted from 0x20053B38 to 0x2040D96C (which calls
  0x20053B38 then 0x2040F350), 0x2006A0AC to 0x2040D9A4; no ARM bl/blx to osThreadCreate,
  osThreadSetPriority or irq_handler_register in the additions. [C]
- **Versions**: all 31 RTX_Conf blocks re-read; OS_TASKCNT, os_stackinfo, os_stack_sz, TCB pool,
  .data base/size and .bss end match section 12 exactly. [C]
- **Clock (claim tagged [I])**: consistent with the code as stated; still unproven. [I]
- **Sample of 22 JSON functions** re-read: osMessageCreate (-> svc 0x202E7088), osTimerStart
  (-> 0x202E73E0), svcSignalWait (rt_ms2tick, rt_evt_wait), rt_mbx_wait, rt_resort_prio,
  rt_free_box, __set_mode_usr, ld_bp_invalidate_all (BPIALL), ld_mmu_cache_on, ld_get_sctlr,
  ld14_power_key_held, ld14_flash_write_marker_b, ld14_flash_wait_ready, ld14_flash_wait_ready_or_clsr,
  ld14_pmu_read_ccnt, rand (LCG 1103515245/12345, >>1), strncmp, mmu_attr_set_ap1 (bit 11),
  gic_init (tail call 0x20106054), _sys_stub_m1b (return -1), c_dabt/c_pabt/c_undef. All but the
  abort handlers (below) agree with their JSON roles. Thread-entry names (task_*) are [I] and were
  not re-derived.
- **Tables re-checked**: RTX_Conf (8.1), scatter-load (6.3, all 20 words), live MMU map (7.1),
  TCB layout (8.4, through the dump's 30 TCBs), thread-definition table (8.6), heap bounds (7.5),
  one semaphore (0x203C7410 -> id at 0x20411204) and one timer def (0x203C6518 {0x201D7DF4,
  0x20522708}, periodic).

Wrong or overstated, and what was changed:
1. **SVC stack depth** (headline, 7.4, open question 6): the "non-zero words down to
   0x2080B978, 1.6 KiB deep, ~350 bytes left" reading was wrong. Those words, and those at
   0x2080B800-0x2080B81B (which are above the L2 table, not "the end of" it), are the loader's
   LZSS ring residue; actual use was ~0x104 bytes. Rewritten; the JSON gains a
   `loader_lzss_ring_residue` item and a note on `stack_svc_top`.
2. **Abort handlers "spin forever"**: overstated. c_dabt_handler/c_pabt_handler switch on
   FS = FSR[10]<<4 | FSR[3:0] and return (retry) for FS 0x19, 0x1C, 0x1E. Headline, vector
   table and JSON roles amended.
3. **system_reset_wdt_noirq 0x20068440**: wrong entry and role. The function starts at
   0x20068420, saves I like the other one, and first writes 0xEF to SYSCR2. Table row and JSON
   entry corrected (renamed system_reset_wdt_ram_wp).
4. **"byte-loop memmove"**: overstated; forward copies are word-wide when both pointers are
   aligned. Section 10 text and JSON role amended.
5. **Thread table (8.6)** was missing four static definitions (0x20308654, 0x20308664,
   0x20308684, 0x20308694), three of them live (ids 6, 11, 20). Rows added. The JSON already
   had them.
6. **IRQ table (8.9)** omitted live ID 235 (0x201045C8). Row added; the source decode is [I].
7. **v14 overwritten read-only data**: the 0x202F6AB8 region is 6,708 bytes (6.55 KiB), and it
   is not the only changed read-only range; the others are listed in section 11 (none touch this
   subsystem's code or tables, so the "byte-identical" claim stands).
8. Headline "bootstrap touches only ..." limited to the stock bootstrap (v14's loader also
   touches WRCSR, port 1 and the flash). Section 12 column renamed, since 54 counts main and timer.
9. JSON: 61 exact-duplicate data records removed (310 -> 249); no unique content was dropped.

Not checked: the per-row semaphore/queue/pool/timer tables beyond the two samples, the
cross-version "idle routine located by byte pattern" claim, the GIC-ID decodes marked [I], the
LZSS byte-for-byte slot-check measure routine (0x20004B60) beyond its call contract, and the
roles of most [I] thread entries.

<!-- synthesis-notes:start -->
## Synthesis notes (15, cross-study)

Added by the synthesis pass. See README.md for the whole-firmware view.

**Incoming cross-references**
- 02-interrupts-drivers: RTX SVC handler 0x200056b4, SGI0 switch 0x20005954, tick 0x200059b8, kernel init 0x202e5aac/0x202e5e08, MMU tables 0x201066f0 (translation table 0x20000000), cache init 0x20106dbc. The Thumb kernel writes GICD_IPRIORITYR for SGI0 and the tick itself (rt_sys_init 0x202e6a5c/0x202e6b40; both end up at 0xf0).
- 11-storage-update: running-slot detection 0x200ec61c and graphics-pack load 0x20068364; the SD and FS tasks use the RTX primitives at 0x202e5xxx.
- 13-v14-icap: stock loader at 0x20004000 (SPIBSC 0x3fefa000, LZSS 0x200044a0) and the v14 A/B loader (0x20004890).
- 14-misc-protection-power asked which RTOS this is: it is RTX v4 for Cortex-A (this doc, [C]).

**Open questions answered elsewhere**
- Q12, the 16-character token at 0x20005040 (image+0x40): it is the image-ID lock that the updater checks (11-storage-update §3, [C]). E images carry one ID, J images another, and a third "universal" ID is also accepted.
- Q8, GIC IDs: 78 = VDC5 GR3_VLINE0, 130-133 = OpenVG INT0-3 (openvg_isr 0x20181ae8), 271 = RSPI0 SPRI0 (DV-DSP link), 302-304 = SDHI0 (02-interrupts-drivers §3).
- Q7, thread roles: 0x200568b8 is dsp_fft_task (audio-scope FFT, 07-audio-dsp); 0x20061eec is sd_task_main (11-storage-update); 0x201fc8c0/0x20202738/0x20202ab4 are network/RS-BA1 tasks (10-network, 04-civ); 0x2023c2a4..0x202480b0 are DV gateway tasks (09-dstar-dvdsp).
- Q11, where ICAPRT creates its thread: not answered by 13-v14-icap either; still open.

**Conflicts resolved**
- MTU2 application tick: this doc and 02 give ch3 TGRA=8000 at P0phi 32 MHz = 250 us (4 kHz). 14-misc-protection-power quoted ~8 ms from front-panel.md; the 250 us figure is the one backed by register values. The 32 MHz P0phi itself is still unconfirmed (Q1).
- IRQ handler table: 587 entries (IRQCount, 02 verify), although the GIC is initialised for 608 IDs.
<!-- synthesis-notes:end -->
