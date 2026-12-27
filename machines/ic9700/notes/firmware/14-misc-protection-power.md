# IC-9700 main CPU — power, protection, timers, reset and miscellany

Subsystem 14 ("everything else"): the power on/off/standby state machine, the
reset/watchdog primitives, voltage/current/temperature metering and protection,
the CPU exception vectors, the timer helpers, hidden service/test features, and
a sweep of third-party libraries and leftover code. Addresses are E1.50 main-image
(`AVSX3913 V5.43-E00`, load 0x20005000, ARM unless noted). Tags: [C] read in the
image / confirmed against the emulator or other agents' notes, [I] inferred, [U]
unknown. Builds on `notes/bring-up.md` gates 3-5, 20-21 and 26; those remain the
primary record for the gate-by-gate boot and for the SD updater's own WDT reset.

Private machine-readable copy: `private/ic9700/re/14-misc-protection-power.json`.

---

## 1. Reset, exception vectors and the fault path

The reset vector table sits at the image base; `ldr pc,[pc,#24]` jumps into eight
handlers whose addresses are at 0x20005020..0x2000503c (and the build string
`AVSX3913 V5.43-E00` is inline at 0x2000504e, after a 14-character tag at 0x20005040;
*verifier: was given as 0x2000503f, which is inside the vector address table*). The
sixth slot (0x200051c8, the reserved vector) is a `b .`.

| Vector | Addr | Name | Role |
| --- | --- | --- | --- |
| Reset | 0x20005060 | `boot_reset_vector` [C] | clears SCTLR M/I/C/A, sets per-mode SPs (FIQ/IRQ/ABT/UND/SYS/SVC), then low-level init and `cpu_startup_c` |
| Undef | 0x200050e0 | `exc_undef_handler` [C] | SRS, decode opcode, C handler 0x20106fe8 |
| SVC | 0x200056b4 | `exc_svc_handler` [C] | extract SVC immediate, C dispatcher |
| Prefetch | 0x20005154 | `exc_prefetch_abort` [C] | IFSR/IFAR, C handler 0x20106f54 |
| Data | 0x2000518c | `exc_data_abort` [C] | clrex, DFSR/DFAR, C handler 0x20106ec0 |
| IRQ | 0x200051cc | `exc_irq_handler` [C] | GICC_IAR read, nesting counter, table dispatch, EOI |
| FIQ | 0x2000528c | `exc_fiq_handler` [C] | `b .` — FIQ is unused |

`cpu_startup_c` (0x200052a4 → thumb 0x200052cc) runs the `.init_array` constructors,
zeroes BSS, then starts the RTOS kernel (0x202e5aac) and its idle thread (0x202e5e08).

The abort C classifiers (`data_abort_classify` 0x20106ec0,
`prefetch_abort_classify` 0x20106f54) build FS = FSR[3:0] | FSR[10]<<4 and index a
0x1d-entry jump table with FS-2. Every status code spins in `b .` **except FS 0x19,
0x1C and 0x1E** (ARMv7 short-descriptor: synchronous parity error on a memory access /
on a level-1 / level-2 table walk), which `bx lr`; the asm wrappers then `rfeia` back
to the faulting instruction (data: lr-8, prefetch: lr-4), i.e. the access is silently
retried [C, verifier]. Beyond that there is **no fault logger, core-dump or
recovery**, and since nothing kicks the WDT as a watchdog (§2) a real abort hangs the
CPU until power is cycled. `undef_classify_fpu` (0x20106fe8) recognises a cp10/cp11
(VFP) instruction in ARM or Thumb encoding, enables the FPU (0x20005500) and returns
the instruction length so the wrapper re-executes it; anything else spins at
0x20107024.

*Verifier correction:* 0x20106e98 is **not** an assert/halt sink. It is referenced
only from a task-descriptor table at 0x204093e4 (`{0x20106e98, 0xf3, 1}`), it calls
`irq_register_handler` for GIC ID 0 (SGI0) and ID 0x86 (134 = OSTMI0, the OSTM0
interrupt) with the scheduler-entry stubs 0x20005954/0x200059b8, issues `SVC #1`, and
falls into 0x200843f4, which is the main task's forever loop around `power_boot_top`.
It is renamed `main_task_start` [I]. (It registers handlers; it does not disable IDs.)

**IRQ dispatch**: `exc_irq_handler` reads GICC_IAR, increments `irq_nest_count`
(0x20411888), looks the ID up in a per-ID C-handler pointer table at **0x204f49a8**
(count word at 0x20410a8c), calls it with interrupts re-enabled (nested), then
writes GICC_EOIR. Handlers are installed with `irq_register_handler` (0x20106e40).

### GIC / INTC register helpers
`gic_enable_id` **0x20105ccc** (writes +0x100, ISENABLER), `gic_disable_id`
**0x20105cec** (writes +0x180, ICENABLER) — *verifier: these two were swapped in the
first draft; the base literal is 0xE8201000* — `gic_set_pending` 0x20105d0c (+0x200),
`gic_clear_pending` 0x20105d2c (+0x280), `gic_set_priority` 0x20105d94 (byte at
0xE8201400+id), `gic_set_target` 0x20105c08 (byte at the ITARGETSR block). The
set/clear helpers compute `0xE8201000 + off + id/32*4`. So the power-key ISR *disables*
ID 0x25 on entry, and the `irq_cfg_*` routines end by *enabling* their ID.
`irq_unregister_handler` 0x20106e68 zeroes a table slot.
The RMW register helpers `rmw_byte_field` 0x204088f8, `rmw_half_field` 0x20408910,
`rmw_word_field` 0x20408928 (and the read-only field getters `read_byte_field`
0x20408940 / `read_half_field` 0x20408950 / `read_word_field` 0x20408960, which return
`(*reg & mask) >> shift`; *verifier: 0x20408940 was called rmw_bit_poll, it writes
nothing*) are the
universal `(reg, value, shift, mask)` read-modify-write used everywhere in this
subsystem; worth naming because every GPIO/INTC/CPG touch goes through them.

---

## 2. The watchdog and self-reset

The WDT (0xFCFE0000, RZ/A1H manual ch.12) is never used as a liveness guard (no
periodic WTCNT write and no WTOUT/ID 137 handler was found). It has three uses
(*verifier: the first draft said "only as a reset primitive"*): the two forced-reset
routines below; the **standby-release oscillation-settling counter** — just before
`wfi`, `power_standby_loop` writes WTCSR=0xA518 (interval mode, TME=0), WTCNT=0xB1,
WTCSR=0xA51E (CKS=6), which is the RZ/A1 procedure for timing the clock restart on
leaving software standby, not an unlock sequence; and **reset-cause detection** —
`power_boot_top` reads WRCSR (0xFCFE0004) at 0x2006b73c and hands the byte to
0x200e197c, which on WOVF (bit 7) compares a 16-byte RAM signature and sets
0x20410665/0x20410666 [C].

Two near-identical routines arm it and spin:

- `wdt_force_reset` **0x20068478** [C]: masks IRQs, writes WRCSR=0x5a5f (RSTE),
  WTCNT=0x5afe, WTCSR=0xa55f then 0xa57f (WT/IT watchdog mode, TME, CKS=7 → ~2 ms to
  overflow), then `b .` until the chip resets. Called from the standby loop, the
  LAN-standby loop, 0x2006c038 and 0x200b90e4.
- `wdt_force_reset_stbcr` **0x20068420** [C]: same, but first writes 0xef to CPG
  **0xFCFE0404** (*verifier: this is not STBCR4, which is 0xFCFE0424; on the RZ/A1H
  map 0xFCFE0404 is SYSCR2, the on-chip-RAM write-enable register* [I]). Its only
  caller is `power_standby_loop` at 0x20068bd4, taken when power-mode byte 0x20410660
  == 2; other values use 0x20068478. (*The first draft said "reached only from the
  full power-off at 0x20068e88"; 0x20068e88 calls `standby_enter_prep` 0x200683c0.*)
  Callers of 0x20068478: 0x20068504, 0x20068bd0, 0x2006c038 (tail of
  `p4_11_low_handler`), 0x200b90e4 (`lan_standby_loop`).

Three more copies live in the firmware-update subsystem and use the soft-reset
register block (0xfcfe0434/0438/043c/0468) rather than, or in addition to, the WDT:
`flash_wdt_reset_a` 0x2017f2c4, `flash_wdt_reset_b` 0x2017fdb0, `module_soft_reset`
0x201819cc. These implement the "rewriting complete → restart" behaviour that
`bring-up.md` gate 21 observed after an SD firmware update. `ether_soft_reset`
0x201fb640 is the LAN driver's own reset but shares the STBCR block.

QEMU models the WDT in `hw/rza1/wdt.c` (overflow → `qemu_system_reset`), which is how
the emulator reproduces the post-update auto-restart.

**Auto power-on after a watchdog reset** is driven by EEPROM, not the WDT: the
`power_flags` word at logical EEPROM 0x3fb40 (RAM 0x2041065a, shadow 0x2041065c) has
bit 7 = "the radio was on". `power_on_hw_init` sets bit 7, clears bit 4 and saves it
(0x2006b080..0x2006b09c); `save_power_flags` (0x20068d24) writes EEPROM only when the
word differs from its shadow, and is called from power-off (0x20068e40) and four other
sites. In `power_boot_top` the decision r4 (1 = power on) is [C, verifier]:

```
if (!slot/settings-checks-failed && (flags & 0x10)) power on, restore flags byte 1
else if (warm_restart_flag 0x20410667 == 1)          power on
else if (WRCSR & 0x80  /* WOVF: last reset was the WDT */) on = flags bit7
else if (slot/settings checks failed)               r4 = 2 (special path)
else                                                on = flags bit7
```

So bit 7 decides both after a WDT reset **and** on an ordinary DC power-up; the WDT
case differs only in also setting r5 (WDT-reset marker). Bit 4 is a second
"come up on" request [I]. The first draft's summary was right in substance but
narrower than the code.

---

## 3. The power state machine

The overall shape (call graph, main paths):

```
main_task_start 0x20106e98 → main_task_loop 0x200843f4  (RTOS main task, loops forever)
  └─ power_boot_top 0x2006b70c
       active_slot_select 0x20068364 ─ lz_decompress_slot 0x20068294   (which flash half)
       load_power_flags 0x2006b6e4                                      (was-on bit)
       ├─ cold boot ─ power_on_dispatch 0x2006b538
       │                ├─ power_on_hw_init 0x2006b068   (full HW bring-up)
       │                │     irq0_6_civ_wake_cfg, gpio_run_config, adc_init, …
       │                │     unit_version_classify 0x200698a8  → "Updating FRONT CPU…" alarms
       │                │     keycombo_* (power-on key combinations, §6)
       │                ├─ ui_warm_restart 0x2006a0c8   (app/UI (re)start, reason dispatch)
       │                │     all_reset_body 0x2006a090 / partial_reset_body 0x2006a068
       │                └─ main_run_loop 0x200b8c74  / lan_standby_loop 0x200b9048
       │                      └─ P4_11 low → p4_11_low_handler 0x2006bdf0 → wdt_force_reset
       └─ standby ─ power_standby_loop 0x20068aac  (wfi)
                      irq5_pwrkey_handler 0x20068920 wakes it
  (a warm restart returns up to main_task_loop, which sets 0x20410667=1 and re-enters
   power_boot_top; 0x200843e0, the first draft's "main_task_entry", is a 4-instruction
   helper that clears byte 0x204103e6[r0])
```

### Standby / off (`power_standby_loop` 0x20068aac) [C]
This is the "radio on DC, powered off" state (bring-up.md gate 4, re-read and
extended here). It puts SDRAM into self-refresh (`sdram_selfrefresh_enter`
0x20100288: BSC SDCR 0x3FFFC04C bits 11:10 = 3), writes PSR8 (0xFCFE3120) = 0x04000000
(P8_10 low), polls the POWER key released (10 ms steps), then enables its wake sources
one by one: `irq_cfg_src_0x25_pwrkey` (IRQ5), `irq_cfg_src_0x26` (IRQ6),
`irq_cfg_src_0x22` (IRQ2) and — only if setting byte 0x204811ab+0x9f is non-zero —
`irq_cfg_src_0x20` 0x200686d4 (IRQ0). If 0x2041065e == 0 it sets ICR1 IRQ3S = 00 (low
level). Net effect is GICD_ISENABLER1 = 0x65 as bring-up.md gate 4 observed in the
emulator; there is no literal 0x65 write [verifier]. It writes 1 to 0x3FFFFF80 before
and 0 after the sleep [U: purpose not identified], times the clock restart with the
WDT in interval mode (WTCSR 0xA518 / WTCNT 0x5AB1 / WTCSR 0xA51E — *verifier: the
first draft called this an unlock sequence*), writes **STBCR1 (0xFCFE0020) = 0x80** and
executes `wfi` at **0x20068c18** [C]. On wake it disables IDs 0x26, 0x22, 0x20, 0x23 and
0x25 (so IRQ3 is also expected to be armed at times [I]). Wake-source net names
(IRQ0 "USB", IRQ2 "[REMOTE] CI-V busy") are from earlier notes, not re-proved here [I].
Before the wfi, if (0x2041065e != 0 and P4_11 high) or 0x2041065f != 0, it does not
sleep at all but takes a WDT reset (`wdt_force_reset_stbcr` if 0x20410660 == 2, else
`wdt_force_reset`). If `pwrkey_ignore_flag` is set after the wake it loops back to
sleep; otherwise it falls out to 0x200683f0 and bring-up.
`mtu2_stop_for_sleep` (0x20005bc8) is called in the inner idle loop when the counter
at 0x204aee94+0x14 exceeds 200.

### Power key (`irq5_pwrkey_handler` 0x20068920 / `irq_cfg_src_0x25_pwrkey`
0x200689ac) [C]
POWER is **P1_5** (PPR1 bit5), active-low, GIC ID 0x25 (37 = IRQ5). The
configuration routine puts P1_5 in alternate mode 4 (PFC1/PFCE1 bit5 set, PFCAE1
clear, PMC1/PIPC1 set) and registers the ISR at priority 0x10. The ISR first
*disables* ID 0x25 and clears IRQRR (0xFCFEF804) bit 5; if P4_11 (PPR4 bit11) is low
it returns to standby; otherwise it re-initialises OSTM1 and times how long P1_5 stays
low, up to 90 000 µs. Released before 90 ms → `pwrkey_ignore_flag` (0x204103a5,
= 0x2041039a+0xb) = 1 (spurious, re-sleep); still held at 90 ms → flag = 0 (power
on). Then OSTM1 is stopped and its clock gated. [C, verifier re-read; also
bring-up.md gate 5 in the emulator.]
**P4_11** is a supply-good / front-unit-present gate: the service manual carries no
`P4_11` function on the main CPU bus pads (it multiplexes CRXD/CBSY/DX_REC), so its
"idle high" behaviour is modelled but the real net is still [U].

### Power-on bring-up (`power_on_hw_init` 0x2006b068) [C]
The full cold-start: DMAC/FPGA/sub-CPU/audio init (covered by other agents), the
CS2 **CPLD power-latch** writes (`mov r0,#0x08000000; ldrb[r0,#2]; orr #8`/`#0x10`),
the unit version checks, and the settings load. `unit_version_classify` (0x200698a8)
compares the strings collected at 0x204799dc against the build's expected unit
versions (2.00-000 etc.) and returns a code to 0x200384a0, which raises the
"Updating … firmware" alarm dialog (bring-up.md gates 14/19 have the alarm walk).

### Power off (`power_off_sequence` 0x20068dbc / `shutdown_subsystems` 0x20068f54) [C]
Holding POWER 1 s runs the orderly shutdown: `save_power_flags`, then
`shutdown_subsystems` walks every UI/DV/LAN/FT8 module's stop-and-flush entry and
waits each to idle while `shutdown_progress_dialog` (0x20068f10) shows
"POWER OFF…" (counters at 0x204aee94). It then stops the ADC (`adc_stop`), the final
amp, and the interrupt subsystems, and enters `power_standby_loop`. The remote
"Standby/Shutdown" dialog (manual SET > Network > Power OFF Setting) sets the reason
bytes at 0x20410660/0x2041065f via `set_restart_powerflags` (0x200ddc0c): "Standby"
re-arms the CI-V wake, "Shutdown" goes to full standby.

### Deep / charge paths
`p4_11_low_handler` (0x2006bdf0; first draft `deep_sleep_or_charge`) is entered when
a run loop sees P4_11 low (PPR4 bit11): callers 0x200b903c, 0x200b96bc and
0x2006c254 all test PPR4 bit11 first [C]. It writes PSR8 (0xFCFE3120) = 0x10000000
(P8_12 low), PSR5 (0xFCFE3114) = 0x00400000 (P5_6 low), sets bit 4 of the CS2 byte at
0x08000002, PSR2 (0xFCFE3108) = 0x00040000 (P2_2 low), PSR8 = 0x04000000 (P8_10 low)
— *verifier: the first draft called 0x114 "PSR2"; PSRn is 0xFCFE3100+4n* — then
depending on 0x200daeac() (1 or 2) runs a UI/DSP shutdown and a display loop, saves
via 0x20057d04/0x20052090, waits while 0x20410001 != 0 for **MTU2 TSR_0 (0xFCFF0305)
bit 1** (TGFB_0), clears 0x20410001 and ends in **`wdt_force_reset`** at 0x2006c038.
*Verifier corrections: it ends in a WDT reset, not a "WDT-less standby", and
0xFCFF0305 is the MTU2 channel-0 status register, not an RTC bit, and it is polled
here, not in `charge_mode_loop`.* `charge_mode_loop` (0x2006c03c, entered from
0x200b8ff0 when 0x204103a3 != 0) is a reduced-init run loop that keeps going while
P4_11 is high and calls `p4_11_low_handler` when it drops [C]; "charge" is the first
draft's guess [U]. These are the firmware side of
the **CAPONS supercap / P9_1** backup described in the service manual (the P9_1 pad
carries CAPONS; the supercap keeps the RTC and settings alive across a power drop).
The exact P9_x drive is still being pinned down [I].

### LAN standby (`lan_standby_loop` 0x200b9048) [C]
When Network Control is on, the radio can sit powered-off but LAN-alive: this loop
(called once, from 0x20069824, between `sdram_selfrefresh_enter` and FRQCR CKOEN
changes) waits for event bytes 0x2041066f >= 2 or 0x20410670 != 0, services
CI-V/LAN, and then: if 0x204103a1 == 0 it returns; if set and P4_11 high it keeps
looping; if set and P4_11 low it takes `wdt_force_reset` (a full CPU reset, which
lands back in `power_boot_top`; "re-sleep" in the first draft means this).
That is what lets wfview/remote power the radio on and off (bring-up.md gates 26/27).

---

## 4. Warm restart (soft reboot without a power cycle)

Many events restart the application without cutting power. `request_warm_restart`
(0x2006c2f0) stores a reason code in `restart_reason` (0x20410669) and raises the
restart event (0x200f0918); `main_task_loop` then re-enters `power_boot_top`, and
`ui_warm_restart` (0x2006a0c8) dispatches on the reason. Reason codes, their callers
and what the dispatcher does (*verifier: table rebuilt from the dispatch code at
0x2006a11c..0x2006a248; the first draft had 1, 3 and 0xb wrong*):

| Reason | Caller(s) | Dispatcher action / meaning | Tag |
| --- | --- | --- | --- |
| 1 | 0x2001713c (CI-V `1A E0`, password `SX-3913 Adjust`) | restart into **adjust mode**: `boot_service_mode` 0x2041061b = 1 | [C] code, [I] name |
| 2 | 0x20006d08, 0x20017164 (CI-V `1A E1`) | reload: 0x2000657c(0), `eeprom_load_blocks` 0x200428d0, settings save 0x20053b38 | [C] |
| 3 | 0x20017080 (CI-V `1A D0`, no password) | **All Reset**: sets 0x2041039a+1 = 1 and runs `all_reset_body` 0x2006a090 — the same body the PBT+V/M power-on combo runs | [C] |
| 5 | (no direct caller found) | **Partial Reset**: 0x2041039a+2 = 1, `partial_reset_body` 0x2006a068 | [I] |
| 6-9 | 0x20006da0..0x20006dd0 (in 0x20006d34), 0x200069b4 (0x20006984, 6+n) | 0x2041061b = 4, then 0x2000e5e4(0 / 0x1b / 0x29 / 0x34) | [C] |
| 0xa | 0x2000e574 (inside 0x2000e4d0) | same as 1 (0x2041061b = 1) | [C] |
| 0xb | 0x200b93b8 (in 0x200b92fc) | issued when 0x20410864 == 0 and 0x2007bf8c() is true (flags 0x204105f6 bits 1/4/5, or bit 6 of the register at 0xE8009010 clear); handler re-reads EEPROM blocks (0x200428d0) and saves settings. **Not All Reset**; looks like a resync after a hardware-status event | [U] meaning |
| 0xc | — | skips the post-restart re-init (branch at 0x2006a244) | [I] |

`shutdown_subsystems` is the shared teardown body for both the restart and the
power-off, so a reset is really "tear everything down, then come back up in the same
process". The **Partial Reset** / **All Reset** the manual documents (MENU > SET >
etc, or PBT+V/M held at power-on) land here: CI-V `1A D0` issues reason 3, and the
PBT+V/M power-on combo (`keycombo_pbt_vm_allreset` 0x2006af8c, called at 0x2006b2e0)
stores its result in 0x2041039a+1 and, when set, calls `all_reset_body` 0x2006a090
directly (0x2006b318). The partial-reset combo slot is a stub: 0x2006af84 always
returns 0 (stored to 0x2041039a+2 at 0x2006b368) [C, verifier].

---

## 5. Timers

- **OSTM1** (0xFCFEC400) is the microsecond busy-wait clock; the firmware converts
  µs to counts with the doubles 32 000 000 / 1 000 000, i.e. it assumes 32 MHz.
  `ostm1_elapsed_us` (0x20005b40) returns 1 once CNT (0xFCFEC404) reaches the given µs;
  `delay_us_block` (0x20005b90) = start, spin, stop. *Verifier: the four helpers were
  misnamed; by register (TS +0x14, TT +0x18, CTL +0x20, STBCR5 0xFCFE0428 bit0 =
  MSTP50) they are:* `ostm1_init` 0x20005ae4 (ungate clock, TT=1, CTL=2),
  `ostm1_stop_gate` 0x20005b10 (TT=1, gate clock), `ostm1_start` 0x20005b30 (TS=1),
  `ostm1_stop` 0x20005b80 (TT=1). [C]
- **OSTM0** (0xFCFEC000, GIC 134) is the RTOS tick: `main_task_start` installs its
  handler; `standby_enter_prep` 0x200683c0 disables ID 134, sets OSTM0 TT and gates
  STBCR5 bit1; `standby_exit_restore` 0x200683f0 reverses it. [C]
- **MTU2** (0xFCFF0000) channel 3 is a periodic tick: `system_tick_init` 0x20005d80
  sets TCR_3=0, TGRA_3 (0xFCFF0218) = 0x1f40, TIER_3 TGIEA, and registers
  `tick_handler` 0x20005c74 on GIC 154 (0x9a = TGI3A) at priority 0x18. *Verifier: the
  first draft's "~1 s tick" is not supported; front-panel.md's "0x7d ticks = 1 s"
  implies an 8 ms tick [I].* `mtu2_stop_for_sleep` (0x20005bc8) disables IDs
  0x92/93/96/9a/9c/9d/a1 (TGI1A, TGI1B, TGI2A, TGI3A, TGI3C, TGI3D, TGI4C), clears
  TSTR (0xFCFF0280) CST0/1/3/4 and zeroes TIER_0/1/3/4. `mtu2_clock_enable` 0x20005bb4
  clears STBCR3 (0xFCFE0420) bit 3.
- **WDT** — §2.

---

## 6. Voltage / current / temperature metering and protection

The final-amplifier telemetry is read by the RZ/A1 **S12AD** 12-bit ADC at
**0xE8005800**. `adc_init` (0x200fb994) ungates its clock (CPG 0xfcfe0420/042c), puts
the port pins in analog mode, and writes ADCSR (+0x60)=0x20bf (continuous scan).
The port setup selects P1_9, P1_10, P1_11, P1_12 and P1_14 (mask 0x5e00 in PMC1/PFC1/
PFCE1/PFCAE1/PBDC1), i.e. AN1, AN2, AN3, AN4 and AN6. `adc_read_meters` (0x201018bc,
a larger per-pass meter update; base 0x204799dc, r5 = +0x500 = 0x20479edc) copies them
at 0x201019b4..0x201019f4 [C, verifier]. *`adc_meter_latch` 0x20101774 does not latch
anything: it zeroes the meter fields (+0x5a..+0x64 and others); renamed
`meter_shadow_clear`. No reference to 0x20479f30 exists; the "raw block" is
unsupported.*

| Shadow addr (offset) | ADC source | Scaling | Getter | Meter (name from first draft) | Tag |
| --- | --- | --- | --- | --- | --- |
| 0x20479f36 (+0x5a) | ADDRD +0x06 (AN3) | >>6, only if 0x20410a2a bit5, else 0 | `meter_get_vd` 0x2009a6b8 | VD | [C] wiring, [I] name |
| 0x20479f38 (+0x5c) | ADDRE +0x08 (AN4) | >>6, only if 0x20410a2a bit5, else 0 | `meter_get_ref` 0x2009a8ec | REF / SWR | [C] wiring, [I] name |
| 0x20479f3a (+0x5e) | ADDRG +0x0c (AN6) | >>6, only if 0x20410a2a bit5, else 0 | `meter_get_po_or_for` 0x2009a8e0 | Po / FOR | [C] wiring, [I] name |
| 0x20479f3c (+0x60) | ADDRC +0x04 (AN2) | **>>4** (12-bit kept) | `meter_get_id` 0x2009a6ac | ID | [C] wiring, [I] name |
| 0x20479f3e (+0x62) | ADDRB +0x02 (AN1) | >>6 | `meter_get_temp` 0x20099ee8 | TEMP | [C] wiring, [I] name |
| 0x20479f40 (+0x64) | not ADC (0x20101c60, from a 0x14c field) | — | 0x2009a8f8 | ? | [U] |

The three channels zeroed unless 0x20410a2a bit 5 is set look TX-only (Po, REF and,
oddly, the one called VD), which suggests the VD/REF/Po names may be partly swapped;
the assignment of names to AN channels was not proved by code and needs the service
manual's ADC-pin net list [I].

`meter_peak_vd_id` (0x2009a6c4) keeps a peak-hold (cleared unless the hold flag
0x20410875 bit5 is set). `temp_meter_render` (0x200551d4) formats TEMP for the bar.

**Protection**: the manual states the "LMT" icon lights and output is reduced or the
radio shut down when the PA FETs run too hot or VD falls to the red zone, and
troubleshooting says to wait for the FET temperature to drop. The firmware side is
the APC/ALC path (owned by the RF/FPGA agent — the strings `POWER DOWN`,
`VD APC …%`, `*THML LEVEL`, `ID APC REF *`, `POWER * MIN` at 0x203deexx-0x203df1xx
are its calibration/limit table). What belongs here: the ADC feeds those meters, and
the TEMP/VD readings are the inputs the protection and the APC loop act on. A single
dedicated "overheat → shut down" routine was **not** isolated in this pass [U] — the
reduction looks to be continuous in the APC loop rather than a discrete trip. Cross-ref
to the RF/FPGA/sub-CPU subsystem. Operating range per the service manual: −10 to +60 °C.

---

## 7. Hidden service / test features

- **Power-on key combinations** — a family of guards run during `power_on_hw_init`
  (called at 0x2006b2e0 and 0x2006b39c..0x2006b424), most behind `service_gate_check`
  (0x2006ac04), reading the held-key bits in the front-unit register image at
  0x2047a03c+0x0d..0x10. `service_gate_check(arg)` returns 1 when
  (0x20410667 != 0 and 0x2041039a+8 == 0) or (arg != 0 and 0x2041039a+8 == 2); the
  first draft's "not remote, not resume" gloss is unproved [I]. *Verifier: the
  first draft's key assignments were checked bit by bit against front-panel.md's key
  map (byte 0x0d: b3 MENU, b4 FUNCTION, b5 M.SCOPE, b6 QUICK; byte 0x0e: b0 P.AMP/ATT,
  b4 EXIT, b5 SPEECH; byte 0x0f: b3 V/M, b7 PBT; byte 0x10: b3 MAIN-knob push) and
  two of them were wrong.* Corrected table:

  | Addr | Keys tested | Extra condition | Effect | Name |
  | --- | --- | --- | --- | --- |
  | 0x2006af8c | **PBT + V/M** (0x0f b7+b3) | gate(0) or 0x20410667 == 0 | returns 1 → 0x2041039a+1 → `all_reset_body` (manual 10-2 **All Reset**) | `keycombo_pbt_vm_allreset` [C] code / [I] key map |
  | 0x2006acfc | **MENU + EXIT** (0x0d b3, 0x0e b4) | 0x2041061b == 0, gate(1) | 0x2041061b = 5 | `keycombo_menu_exit_mode5` — very likely **Touch Screen Calibration** (manual 10-5) [I] |
  | 0x2006acac | none | — | clears 0x204105fe bit1 and builds a dead 8-byte local; reads no keys | `keycombo_stub_acac` [C] (*first draft: touch-cal; wrong*) |
  | 0x2006ad90 | M.SCOPE + MENU (0x0d b5+b3) | P3_2 (PPR3 bit2) low, gate(1) | 0x2041039a+5 = 1, `0x20069ba4(0)` | `keycombo_mscope_menu` [I] (*first draft: All Reset PBT+V/M; wrong*) |
  | 0x2006ae0c | MENU + FUNCTION (0x0d b3+b4) | P3_2 low | 0x2041061b = 1 (the value reason 1 = adjust mode uses) | `keycombo_menu_function_mode1` [I] (*first draft: partial reset*) |
  | 0x2006ac44 | QUICK + EXIT (0x0d b6, 0x0e b4) | not 0x200227e0() | 0x204105fe bit3 | `keycombo_quick_exit` [I] |
  | 0x2006ad48 | MAIN-knob push (0x10 b3) | not 0x200227e0() | 0x2041039a+0xc = 1 | `keycombo_mainpush` [I] |
  | 0x2006ae64 | QUICK + MENU (0x0d b6+b3) | P3_2 low, gate(0) | 0x204811ab+0xa9 = 0, returns 1 | `keycombo_quick_menu` [I] |
  | 0x2006aef4 | SPEECH + P.AMP/ATT (0x0e b5+b0) | 0x204103ef bit0, gate(1) | 0x2000ae20(0), 0x2000ac78, returns 1 | `keycombo_speech_pamp` [I] |
  | 0x2006af84 | — | — | always returns 0 (partial-reset slot compiled out) | `keycombo_partial_stub` [C] |

  The match of MENU+EXIT and PBT+V/M to the manual's documented combinations supports
  the front-panel key map; the other key names inherit its [I].
- **FRONT CHECK MODE** (`front_check_mode` 0x20081e68): a factory self-test screen
  (strings at 0x20307b38: POWER/STANDBY/TX/RX LED, LCD CHECK, BACK LIGHT LOW/HIGH,
  AF/RF MAIN/SUB knob max/min, MAIN/MULTI DIAL up/down, "(POWER to Exit)").
- **Hidden service menu** (`service_menu_build` 0x2014d768): the `- ADJUST -` list
  (strings at 0x20320850) — **ALL RESET, PARTIAL RESET, Auto Repeater Set,
  USB Serial Set (Temporary), DV Check Mode, Repeater Control, Voice Error Display,
  DHCP OFF**.
- **CI-V factory block** (`0x1A D0`–`0xEF`): the service-reset/adjust/DV-check
  handlers near the string block `SX-3913 DV Check / SX-3913 MAC Write / SX-3913
  Adjust` (0x202e8dee / 0x202e8dfe / 0x202e8e0f): `civ_1a_d0_all_reset` 0x20017078
  (no password, reason 3 = All Reset), `civ_1a_d2_dv_check` 0x2001708c (16-byte
  compare with `SX-3913 DV Check`, runs 0x2022ddd8 once), `civ_1a_d7_mac_write`
  0x200170d0 (17-byte compare, sets 0x20410681), `civ_1a_e0_enter_adjust` 0x20017118
  (14-byte memcmp of the received data at 0x20417d95 with `SX-3913 Adjust`, then
  reason 1), `civ_1a_e1_reload` 0x2001714c (reason 2 if 0x204119c7 == 0). *Verifier:
  the first draft tied 1A D2 to the reset; D2 is the DV check. Sub-command numbers are
  from agents 04/05's dispatch tables; the handler bodies were re-read here.* SQ6EMM's
  `UNDOCUMENTED_CIV.md` documents the password strings and semantics; these are the
  IC-9700 handler addresses. Full CI-V coverage is agent 4's; recorded here because
  they drive resets/alignment. The IC-9700 alignment password is `SX-3913 Adjust`
(the 14-byte compare in 0x20017118 is [C]; that 1A E0 reaches it is from agent 04's
table, so the claim as a whole stays [I]).
- **Debug telnet shell** (`debug_telnet_shell` 0x20207290, `shell_exec_line`
  0x20206524, `shell_dispatch` 0x20206a88): a full line-oriented command shell with
  login ("incorrect"), a `--more--` pager, `catch_signal`, "Too many args",
  "Unknown shell command", and a telnet option negotiator (TRANSMIT-BINARY,
  SUPPRESS-GO-AHEAD, LINEMODE, NAWS, "SENT IAC WILL/WONT/DO/DONT" at 0x20207755..).
  Thread entry only — **not reached by the normal boot path** (no caller, no pointer
  table entry found in this pass). It is almost certainly a factory/diagnostic
  console gated behind a build or network condition; whether it can be started on a
  shipping radio is [U]. There is no evidence of a standard debug UART print path
  (SCIF4 carries the front-CPU link, not a console).

---

## 8. Third-party libraries and build info

Found by string scan (addresses are where the identifying strings live; code bytes
not reproduced):

- **libpng 1.6.12** (June 12, 2014) — full error-string set at 0x20181f30-0x2019c758
  ("Application built with libpng-", "libpng version 1.6.12 - June 12, 2014").
- **zlib / inflate-deflate** — the classic messages ("incorrect header check",
  "invalid distance too far back", "need dictionary") at 0x201a25xx and a second copy
  at 0x202b6a0c (the latter looks like a separate inflate used by the font engine).
- **FreeType 2** — `TxtRender_FT2_*` error strings (FT_Init_FreeType, FT_New_Memory_Face,
  FT_Load_Glyph…) at 0x2017d46c-0x2017d9ae.
- **Renesas R-GPVG / OpenVG 2.6.2** and **EGL** — `R-GPVG 2.6.2/`, `Renesas
  Electronics`, the `ERROR!! egl*` set at 0x2017af66-0x2017cb93, EGL/VG extension
  lists at 0x2025dc24 and 0x203c9f98; the LCD wrapper names its source file
  `graphics_drv_wrapper.c` (0x2017f5ff). A PostScript/CID/TrueType font back end
  (StandardEncoding, %!PS-TrueTypeFont, CID-keyed CMaps, DFKaiSho/HuaTianKaiTi CJK
  faces) sits around 0x2025-0x203cc.
- **Renesas RZ/A1 SD Driver Ver4.01** (0x202dee46).
- An **RTOS** with a GRP_FS file system and FAT layer (`GRP_FS:` and `FAT:` error
  strings at 0x201c5-0x201d0), a BSD-style **TCP/IP stack** (Treck-like: `tfArpIncomingPacket`,
  `tfTOELiteDrvRecv`, `tfFtpQuit`, full errno table "Operation not permitted"… at
  0x203c6b39) and a **telnet/FTP** layer — see §7. The specific RTOS kernel name was
  not in the strings. *Verifier: "Treck-style" rests on the `tf*` symbol prefix only
  (the word Treck does not occur) [I]. Licence text does exist: libpng's own copyright
  block ("Copyright (c) 1998-2014 Glenn Randers-Pehrson ...") follows the version
  string at 0x203edc79.* No zlib author string ("Jean-loup") was found.
- Build/version: the main-image header `AVSX3913 V5.43-E00` (0x2000504e; *verifier:
  not 0x2000503f*) and the settings signature `SX3913 V5.41-E00` (0x20057f14, plus
  copies at 0x202eff1c and 0x203dff90). Flash-slot marker `SX3913 V0.10-000` is
  compared by `active_slot_select` 0x20068364 against 0x18ff0000. No compiler-identifying string
  (no "GCC"/"ARM Compiler") survives in the image.

---

## 9. v14 (SQ6EMM) differences in this subsystem

The power/reset region (0x20067f00-0x2006c860) is **byte-identical** to E1.50 except
four single-word call sites that v14 redirects into trampolines in its appended code
region (0x2040xxxx, the image is 23 KB larger):

| Site | E1.50 target | v14 target | What the trampoline does |
| --- | --- | --- | --- |
| 0x2006a0ac (in `all_reset_body` 0x2006a090, not ui_warm_restart) | 0x20067f70 (16-byte EEPROM write via 0x20051e04) | 0x2040d9a4 | on All Reset: zeroes v14's RAM block 0x2040a34c..0x2040a3bf, recomputes a halfword (0x2040d81c), writes 128 bytes to EEPROM logical 0x3e000, re-inits 0x2040a440, sets 0x204105fd bit6, then tail-calls stock 0x20067f70 |
| 0x2006a198, 0x2006a228 (ui_warm_restart) | 0x20053b38 settings save | 0x2040d96c | stock save **then** v14's extra-settings save 0x2040f350 |
| 0x2006b254 (power_on_hw_init) | 0x20053b38 settings save | 0x2040d96c | same save hook |

So v14 does not change the power/reset logic itself; it only hooks settings save and
All Reset so its added settings (the DMR/transverter/apps data) are saved at the same
points and are reset to defaults by All Reset. *Verifier: the word diff of
0x20067f00..0x2006c860 between the two images returns exactly these four addresses
[C]; the first trampoline's role was re-described.* Full v14/ICAP analysis is agent 14's (the ICAP one) —
recorded here as the patched sites touching the power path.

---

## 10. Open questions

- **P4_11** net: supply-good vs front-present. The firmware gates standby wake and
  the deep-sleep/charge entry on PPR4 bit11, but the service-manual main-CPU pad is
  multiplexed (CRXD/CBSY/DX_REC/P4_11). Needs a board trace. [U]
- Exact **CAPONS / P9_1 supercap** drive sequence and which GPIO bit is CAPONS vs the
  CS2 CPLD power latch at 0x08000002. The deep/charge paths touch several port-group
  writes (0x114/0x120/0x124) that are not yet mapped 1:1 to nets. [U/I]
- Is there a discrete **over-temperature/over-voltage trip** function, or is
  protection purely the continuous APC limit? None isolated in this pass; cross-ref
  the RF/FPGA agent. [U]
- Can the **telnet debug shell** (0x20207290) be reached on a shipping radio, and what
  starts its thread? No caller/pointer found. [U]
- The **charge_mode_loop** (0x2006c03c, flag 0x204103a3): what sets 0x204103a3, and is
  this a battery/DC-sag ride-through or a factory charge mode? [U]
- RTOS kernel identity (kernel entry 0x202e5aac, idle 0x202e5e08): the FS/net layers
  look Treck + a Renesas-style RTOS but no kernel name string was found. [U]

---

- (verifier) Which AN channel is VD vs REF vs Po: VD is latched only when 0x20410a2a
  bit5 is set, like Po and REF, which is odd for a drain-voltage reading. [U]
- (verifier) What sets 0x3FFFFF80 = 1 around the standby `wfi` mean? [U]
- (verifier) Reason 0xb trigger: what is the register at 0xE8009010 (bit 6) and the
  0x204105f6 bits 1/4/5? [U]
- (verifier) Purpose of the M.SCOPE+MENU, QUICK+MENU, QUICK+EXIT, SPEECH+P.AMP and
  MAIN-push power-on combinations, and of the P3_2-low condition three of them need
  (a factory jumper?). [U]
- (verifier) What `active_slot_select` decompresses into 0x0C000000 (CS3/SDRAM). [U]

## Cross-references (belong to other subsystems)

- Unit version alarms and the "Updating … firmware" dialogs → settings/update agents
  (bring-up.md gates 14/19); the version table 0x204799dc is shared.
- APC/ALC power limiting, final-amp VD/ID/TEMP interpretation, the `POWER */ID APC/
  *THML LEVEL` calibration table (0x203deexx) → RF/FPGA/sub-CPU agent.
- CI-V `1A D0..EF` command parsing and dispatch (htab at 0x202e8f94) → CI-V agent;
  only the reset/adjust leaf handlers are documented here.
- v14 settings-save/copy trampolines (0x2040d96c, 0x2040d9a4, 0x2040f350) → v14/ICAP
  agent.
- Front-unit register image 0x2047a03c and the key-bit map → front-panel agent
  (notes/front-panel.md); the power-on key combos read it.
- SD firmware updater's own WDT-reset-and-restart → SD/update agent (bring-up.md gate 21).

---

## Verification (skeptic pass, 2026-11-23)

Method: own `arm-none-eabi-objdump` disassembly of `out/main.bin` and
`out_v14/main.bin` at base 0x20005000 (ARM and forced-Thumb), literal-pool and
pointer scans in Python, a word-by-word E1.50/v14 diff of 0x20067f00..0x2006c860, and
pdftotext of the user manual for the key combinations. No emulator runs. Scratch:
`scratch/fwstudy/14-misc-protection-power-verify/`.

Key claims:

| # | Claim | Verdict | Notes |
| --- | --- | --- | --- |
| 1 | POWER = P1_5, GIC 0x25, held ≥ 90 ms with P4_11 high | **confirmed** | 90 000 µs literal, PPR1 bit5, PPR4 bit11, flag 0x204103a5 all re-read. The ISR disables 0x25 (not enables). |
| 2 | Standby = STBCR1 0x80 + wfi at 0x20068c18, wakes on IRQ0/2/5/6 | **confirmed, refined** | IRQ0 is conditional on a setting byte; 0x65 is the net of four enable calls; the 0xA518/0x5AB1/0xA51E writes are WDT interval-mode settle timing, not an unlock. |
| 3 | WDT only a reset primitive, never liveness | **overstated** | Never liveness: confirmed. But also used as standby-release settle timer, and WRCSR.WOVF is read at boot. `wdt_force_reset_stbcr` writes 0xFCFE0404 (not STBCR4) and is called from the standby loop, not 0x20068e88. |
| 4 | Auto power-on after WDT reset from EEPROM bit7 at 0x3fb40 | **confirmed, refined** | Bit 7 also decides ordinary DC power-up; bit 4 and 0x20410667 force power-on. |
| 5 | No fault logger; only VFP undef recovered | **overstated** | Parity-error aborts (FS 0x19/0x1C/0x1E) return and retry. `panic_assert_halt` was wrong: 0x20106e98 is the main task's start. |
| 6 | IRQ table 0x204f49a8, count 0x20410a8c, installer 0x20106e40 | **confirmed** | Table size (2432 bytes) not provable statically: count word is only read. |
| 7 | TEMP/VD/ID/Po/SWR from S12AD 0xE8005800 into 0x20479edc | **wiring confirmed, names downgraded [I]** | Channels AN1/2/3/4/6 and offsets re-derived; `adc_meter_latch` is a clear routine; 0x20479f30 unsupported. |
| 8 | Warm restart via 0x20410669 / 0x2006a0c8; All Reset is reason 0xb | **mechanism confirmed; reason 0xb wrong** | All Reset is reason 3 (CI-V 1A D0) → 0x2006a090. 0xb is a hardware-status resync [U]. |
| 9 | MENU+EXIT → touch cal at 0x2006acac, PBT+V/M → All Reset at 0x2006ad90 | **wrong addresses** | PBT+V/M is tested at 0x2006af8c; MENU+EXIT at 0x2006acfc; 0x2006acac reads no keys; 0x2006ad90 is M.SCOPE+MENU. Tag [C] → [I]. |
| 10 | Telnet shell with no caller | **confirmed** | No BL/B/BLX (ARM or Thumb) and no pointer to 0x20207290; strings present. Stays [I]. |
| 11 | 1A D0/E0/E1 handlers; password `SX-3913 Adjust` | **confirmed, one error** | 1A D2 is DV check, not a reset. 14-byte compare in 0x20017118 confirmed. |
| 12 | FRONT CHECK MODE and `- ADJUST -` menu built in | **confirmed [I]** | Strings referenced from literal pools 0x2008288c/90 and 0x2014dae4..db04 next to the cited functions. |
| 13 | Third-party libraries | **confirmed, minor fixes** | All strings found; "Treck" is inferred from `tf*`; libpng copyright text exists. |
| 14 | OSTM1 µs clock, MTU2 ~1 s tick | **partly wrong** | OSTM1 confirmed (helper names were wrong); "~1 s" tick unsupported (ch3 TGRA3 = 8000, GIC 154). |
| 15 | v14 changes only 4 call sites | **confirmed** | Diff gives exactly the 4 words; 0x2006a0ac is in `all_reset_body`, and the trampoline's job was re-described. |
| 16 | P4_11-low paths, CPLD latch 0x08000002 | **partly wrong** | `deep_sleep_or_charge` ends in a WDT reset; 0xFCFF0305 is MTU2 TSR_0, not RTC; PSR offsets mislabelled. CPLD bit-4 writes confirmed; "power latch" stays [I]. |

Function sample (24 checked beyond the claims): 0x200683c0, 0x200683f0, 0x200684b8,
0x200684c4, 0x20068508, 0x200686d4, 0x2006874c, 0x200687c4, 0x20068820, 0x20068364,
0x20068294, 0x20068d24, 0x2006b6e4, 0x20068dbc, 0x20067fc4, 0x20100288, 0x2010029c,
0x2000e4d0, 0x20006984, 0x20006d34, 0x200b92fc, 0x200b96c8, 0x200698a8, 0x20408940.
Wrong or misleading in the first draft and fixed in the JSON: GIC enable/disable
swapped; the four OSTM1 helper names; `l2c_sync`/`sdram_selfrefresh` (these are BSC
SDCR 0x3FFFC04C self-refresh **enter** 0x20100288 / **exit** 0x2010029c, not L2C);
`irq3_handler_portdma` (it is the IRQ6 handler: mirrors !P1_6 to P8_12 via PSR8);
`irq_cfg_src_0x22` (IRQ2 sense bits, not IRQ4/5); `standby_enter_prep` (stops OSTM0,
not CPG/STBCR1); `rmw_bit_poll` (a read-only getter); `main_task_entry` (wrong
address); `panic_assert_halt`; `adc_meter_latch`; `deep_sleep_or_charge`; the
keycombo names.

Table/struct sample: `irq_handler_table` (layout confirmed, size [I]);
`power_state_block` 0x2041039a (+1 = All-Reset request and +2 = Partial-Reset
request, not "band flags"; +5 set by the M.SCOPE+MENU combo, not All Reset; +0xb
pwrkey_ignore and +0xe wake cause confirmed); `power_flags` 0x2041065a (bit7 confirmed,
bit4 added); `meter_shadow` 0x20479edc (offsets rebuilt above); `restart_reason`
0x20410669 (codes rebuilt); `S12AD` (channel list corrected); `INTC` (ICR0 +0, ICR1
+2, IRQRR +4); `0xFCFE0404` (not STBCR4); GPIO PSR base 0xFCFE3100.

Not re-checked and left as written: the full `shutdown_subsystems` walk, the
`power_on_hw_init` subsystem order, `unit_version_classify` return codes (only its
use of 0x204799dc was confirmed), the telnet shell internals, the font back end
string ranges, and `set_restart_powerflags`.

<!-- synthesis-notes:start -->
## Synthesis notes (15, cross-study)

Added by the synthesis pass. See README.md for the whole-firmware view.

**Incoming cross-references**
- 01-boot-rtos: power key/standby path 0x20068364..0x20068d04, radio_session 0x2006b70c, IRQ3/IRQ5/IRQ6 handlers, STBCR1 standby + WFI at 0x20068c18.
- 02-interrupts-drivers: power-off outputs 0x2006bdf0; P4_11 (PDV) = IRQ3, rising edge at boot then low level in standby.
- 04-civ: power-on/off requests in civ_ctx+0/+1, cause byte 0x2041065b, service restart 0x2006c2f0 -> 0x200f0918/0x200384d8.
- 05-settings-eeprom-cal: live destination bytes 0x204799dc+0x464..0x466 and override +0x480; eeprom_flush_all 0x20052090 on power-off.
- 06-radio-core: tx_inhibited 0x20025b34 and the bypass flag 0x2041061b.
- 10-network: the J1.44 power-sequence fix (flag check before a LAN-side call in 0x2006a0c8) cures an RS-BA1 standby/power-on delay.
- 11-storage-update: the power loop acts on 0x2041065f (set when an update's slot change is pending).

**Open questions answered elsewhere**
- RTOS identity: CMSIS-RTOS RTX v4 for Cortex-A, 55 tasks, 1 ms OSTM0 tick (01 §8) [C].
- Over-temperature: 08 §9 shows the PA temperatures come from the sub CPU. A 14-step thermal table 0x202ed91c drives the fan (DAC ch9) and two protection bits, so there is a discrete thermal step, not only APC [C].
- Telnet shell reachability: 10 found the telnet option engine 0x20207528 but no port binding either.

**Conflicts resolved**
- ADC meters: 08's mapping is used (AN1 Vd at +0x62, AN2 Id at +0x60, AN3/AN4/AN6 forward/reflected/ALC; TEMP from the sub CPU), not TEMP at +0x62.
- MTU2 tick: 250 us (ch3, TGRA 8000), not ~8 ms.
<!-- synthesis-notes:end -->
