# IC-9700 main CPU: interrupts and peripheral drivers

Study 02 of the firmware series. Image: E1.50 main (`AVSX3913 V5.43-E00`, load and run address
0x20005000, ARM). All addresses are main-image addresses unless marked. SQ6EMM's v14 and the 31
official releases were compared where noted.

Tags: **[C]** confirmed (instructions read, or values read straight from the image), **[I]**
inferred (consistent with the code and the RZ/A1H manual but not proven end to end), **[U]**
unknown.

Method. A linear ARM sweep of the image indexed every pc-relative literal load, every `bl`/`b`
target and every `mov`/`movw` immediate. Every literal or immediate in peripheral space
(0xE8000000-0xFCFFFFFF, 0x3FExxxxx-0x3FFFxxxx, CS1 0x04000000, CS2 0x08000000) was followed
forwards through its base register to the loads and stores that use it. Read-modify-write
sequences (`ldr; orr/bic; str`) and calls to the Renesas `RZA_IO_RegWrite/Read` helpers had
their field, mask and value resolved. That gives 2714 register accesses in 391 functions. The
RZ/A1H hardware manual (R01UH0403EJ0700 rev 7.00, in internal research notes)
supplied the interrupt-ID table (Table 7.3), the DMA request table (Table 9.4), the pin function
tables (Tables 54.11-54.33) and the module-stop bits. Net names come from a column-aligned parse
of the service-manual text (`svc.txt`), which is reliable for most pins but not all, so every net
name is [I]. Scripts are in `scratch/fwstudy/02-interrupts-drivers/` (`index.py`, `trace.py`,
`irqreg.py`, `gpiodec.py`, `pinfn.py`, `pins.py`, `appendix.py`).

Facts that matter most:

1. The interrupt layer is the stock ARM/Renesas CMSIS-RZ_A1H code (the one mbed used): a
   587-entry handler table at 0x204f49a8 (IRQCount = 587, initialised data at 0x20410a8c; the
   mbed `Renesas_RZ_A1_IRQ_MAX` 586 + 1) filled by `irq_register_handler(id, fn)` (0x20106e40),
   a CMSIS `GIC_*` library at 0x20105bc0-0x20106060, and RTX on top (SGI0 and OSTM0 handlers).
   [C]
2. `gic_distributor_info` (0x20105be8) forces GICD_TYPER.ITLinesNumber to 0x12, so the firmware
   assumes **608 interrupt IDs** and initialises all of them in the distributor. That is why the
   emulator's GIC needs 608 (bring-up gate 2). The handler table itself has only 587 slots, so an
   ID 587-607 would be EOI'd without dispatch; none is ever enabled. [C]
3. Exactly **73 calls to `irq_register_handler`: 71 installs plus 2 that store NULL (VDC5 VLINE
   teardown 0x20180728/0x20180748), covering 67 distinct GIC IDs**. The ID set is the same in all
   31 official releases and in v14; handlers and priorities were compared for v14 only. The only code-shape change is that 1.30 and later compute IRQ3's ID
   instead of loading it. [C, static scan of every release]
4. All seven SSIF streams share one bit clock and word select: SCUX `SSIPMD_CIM` = 0x4501 slaves
   SSIF1 and SSIF3 to SSIF0's pins, and SSIF4 and SSIF5 to SSIF3's. Only P2_8/P2_9 (SSISCK0/SSIWS0)
   carry the FPGA's clocks. [C]
5. The port-10 "waveform" is a bit-banged 3-wire bus: **P10_12 clock, P10_13 data, P10_15
   strobe**, MSB first, 8/12/16-bit words. It is paced by **MTU2 ch2 compare A** (DMARS 0x4b =
   TGIA_2, not OSTM0 as gate 6 guessed) at 32 MHz/13. The chip is selected through CPLD +0xe. [C]
6. DMA ch0 is an external-request channel: **P1_8 = DREQ0**. It moves one 40000-byte block out of
   the FPGA FIFO at CS1 0x04000000 into RAM once per power-on (BLOCK mode, REN=0 — not re-armed),
   and ch6 copies it to SDRAM; its CS1 +0x000 source region is ARM scratch RAM, so this reads back
   ARM scratch rather than a live FPGA stream, with no further code consumer [OHS 611; see chain note]. [C]
7. The ADC scans AN0-AN7 continuously and the firmware keeps five channels: AN1 VDL, AN2 IDL,
   AN3 FORL, AN4 REFL and AN6 ALCL (PA drain voltage and current, forward and reflected power,
   ALC). [C for the channels; I for the net meanings]
8. P4_11 (net PDV) is IRQ3: the reset path waits up to 0.7 s for it, and while running a low
   level fires an immediate watchdog reset. [C]

## 1. Exception vectors and the IRQ path

Vector table at 0x20005000, eight `ldr pc,[pc,#0x18]` with the addresses following [C]:

| Vector | Handler | What it does |
|---|---|---|
| Reset | 0x20005060 `reset_handler` | SCTLR: I-cache, D-cache and branch prediction off. Stacks: UND at 0x207f1740, ABT -0x100, FIQ -0x200, IRQ -0x200 (FIQ gets no stack of its own), SYS -0x300. Then `bus_pins_init` 0x200fffa4, `mmu_build_tables` 0x201066f0, `board_wait_power_detect` 0x2006c430, `gic_enable` (0x20106e94 -> 0x20106054), RTOS entry 0x200052a4 (SVC stack 0x207f1440, kernel init 0x202e5aac / start 0x202e5e08) [C] |
| Undef | 0x200050e0 | `c_undef_handler` 0x20106fe8: a cp10/cp11 instruction enables VFP (0x20005500) and retries, anything else spins [C] |
| SVC | 0x200056b4 | RTX SVC dispatcher; tail at 0x20005728 does the context switch [I] |
| Prefetch abort | 0x20005154 | IFSR/IFAR to `c_pabt_handler` 0x20106f54: every fault class spins [C] |
| Data abort | 0x2000518c | DFSR/DFAR to `c_dabt_handler` 0x20106ec0: decodes FS[4:0] and spins on real faults [C] |
| Reserved | 0x200051c8 | `b .` [C] |
| IRQ | 0x200051cc | `irq_handler`, below [C] |
| FIQ | 0x2000528c | `b .` (FIQ is never used) [C] |

`irq_handler` (0x200051cc) [C]:

```
srsdb sp!,SVC; cps SVC; push r0-r3,r12; align stack
IRQNestLevel (0x20411888)++
dummy read GICC_HPPIR (+0x18), then id = GICC_IAR (+0x0c)     ; errata ordering
if id == 0 and !(GICD_ISACTIVER0 & 1):                       ; spurious SGI0 (ARM erratum 801120)
     GICD_IPRIORITYR0 = GICD_IPRIORITYR0 ; goto eoi           ; Renesas workaround
if id < IRQCount (0x20410a8c) and IRQTable[id] (0x204f49a8) != 0:
     cpsie i ; IRQTable[id](id) ; cpsid i                     ; handlers run with IRQs enabled
eoi: GICC_EOIR = id ; IRQNestLevel-- ; rfe
```

Handlers therefore nest. A higher-priority (lower number) interrupt preempts a running handler,
because the GIC's running priority masks only equal or lower priorities. The RTX handlers
(SGI0 and OSTM0) do not return through here: they EOI on their own (through the GICC pointer at
0x20313800) and leave through the RTX switch tail 0x20005728. [C]

Call graph of the main paths:

```
reset_handler 0x20005060
 +- bus_pins_init 0x200fffa4 ------- BSC CMNCR, CS1/CS2/CS3 and data/address pins
 +- mmu_build_tables 0x201066f0 ---- mmu_tt_section 0x20106b8c (1 MB sections)
 +- board_wait_power_detect 0x2006c430 (P4_11 / OSTM1, max 0.7 s)
 +- gic_enable 0x20106054
 |   +- gic_dist_init 0x20105e50 --- ICFGR table, all 608 IDs disabled, mid priority, CPU0
 |   +- gic_cpu_interface_init 0x20105ff4 --- BPR=3, PMR=0xff
 +- RTOS start 0x200052a4 ... rtx_irq_setup 0x20106e98 (SGI0, OSTM0 tick) ... tasks:
     system_early_init 0x2006b70c -- WRCSR, GPIO defaults, CPLD defaults, LAN reset, ETHER pins,
     |                                riic0_init, riic1_init
     timers_init 0x200ec61c ---------- ostm1_init_freerun, dmac_set_round_robin, mtu2_tick_init (GIC 154),
     |                                 mtu2_ch0_timeout_init, mtu2_ch4_init
     system_power_on_sequence 0x2006b068 -- irq3_pdv_arm, board_gpio_power_on, cpld_defaults_on,
                                       subcpu_scif3_init, p10bus_timer_init, p10bus_dma_init,
                                       p10bus_send_init_tables, fpgaq_timer_init, rspi0_init,
                                       cpld_fpga_cfg_prepare(+adc_init), fpga_configure,
                                       fpga_identity_check, scope_dma_init, ...
IRQ  -> irq_handler 0x200051cc -> IRQTable[id] (section 3)
tick -> mtu2_tgi3a_tick_isr 0x20005c74 (every 250 us)
          +- 0x200ec5d0, [odd ticks] 0x200ec728, cpld_poll_tick 0x201050e8
          +- [LAN on] 0x201fcd60
          +- [audio run] 7 SSIF stream handlers 0x200e6d60..0x200e7584, 0x200e7698
          +- [every 10th tick] 0x20200c84 ; 0x200d40e8 ; TGRA_3 += 8000
```

## 2. GIC configuration

The GIC is a PL390 (GICD 0xE8201000, GICC 0xE8202000); the RZ/A1H implements priority bits
[7:3] only. [C]

- `gic_dist_init` (0x20105e50): distributor off. It writes 0xff to IPRIORITYR[0] and reads it
  back (0xf8 on this part), and uses half of that, 0x7c, as the default priority. Every ID 32-607
  is disabled, given priority 0x7c (held as 0x78, since bits [2:0] are not implemented) and
  ITARGETSR = 0x0f (the helper masks 0xff with 0xf; only CPU0 exists). ICFGR1..ICFGR33 are loaded with Renesas'
  edge/level table, and the distributor is enabled again. [C]
- Edge-triggered after init (bit 1 of the ICFGR field set), the same set as the manual's Table
  7.3: 41-56 DMAINT0-15, 57 DMAERR, 134/135 OSTM0/1, 190/191, 198/199, 206/207 and 214/215
  (RIIC RI/TI), 285-288 IEBus, 331-338 LIN, 348/349 and 352/353 (SCI), 365-368. Everything else is
  level. IDs 544-607 (ICFGR34+) keep their reset value. [C]
- `gic_cpu_interface_init` (0x20105ff4): SGIs and PPIs disabled with priority 0x7c, interface on,
  BPR=3, PMR=0xff (nothing masked). [C]
- External IRQ pins (IRQ0-7, GIC 32-39) are level at the GIC. Their pin sense is set in the INTC
  front end at 0xFCFEF800 (ICR0/ICR1, latch IRQRR). [C]

Priorities in use (lower = more urgent) [C]:

| Prio | IDs |
|---|---|
| 0x00 | 32 IRQ0 (USB CI-V busy), 156 TGI3C (its bus timer), 247/248 SCIF6 |
| 0x08 | 221-224 SCIF0 (USB CI-V), 157 TGI3D ([REMOTE] bus timer) |
| 0x10 | 37 IRQ5 power key, 225-228 SCIF1, 237-240 SCIF4 front unit, 241-244 SCIF5 |
| 0x18 | everything else the firmware registers (DMA, tick, RIIC, SCIF2/3, RSPI0, SDHI, ETHER, IRQ2/3/6 ...) |
| 0x20 | 78/102 VDC5 GR3_VLINE0/1 |
| 0x30 | 130-133 OpenVG |
| 0x7c, held as 0x78 (default) | every ID not listed here; no registered ID is left at the default |
| 0xf0 | 0 SGI0 (RTX switch), 134 OSTM0 (RTX tick): lowest of all in use. Written by the Thumb RTX kernel, not through `gic_set_priority`: `rt_sys_init` 0x202e6a5c (SGI0) and `rtx_tick_irq_enable` 0x202e6b40 (the ID that `os_tick_init` returns) each write 0xff, read back 0xf8, subtract 1 and write 0xf7, held as 0xf0, then set ISENABLER [C, corrected by the verifier] |

The CI-V bus-sense interrupts sit at the very top because they time the single-wire bus to a few
microseconds (section 6).

## 3. The interrupt table (every registered ID)

Everything that ever goes into IRQTable. "Registered at" is the `bl irq_register_handler` site.
All of these are also enabled by `gic_enable_irq` near the registration (and are disabled
again at the matching stop, standby or updater calls). [C]

| GIC ID | Source | Handler | Name | Prio | Registered at |
|---|---|---|---|---|---|
| 0 | SGI0 | `0x20005954` | rtx_sgi0_switch_handler | 0xf0 (set by RTX) | 0x20106ea4 |
| 32 | IRQ0 | `0x20021e88` | civ_usb_udbsy_irq0_isr | 0x0 | 0x20020b28 |
| 34 | IRQ2 | `0x202e5788` | civ_remote_cbsy_irq2_isr | 0x18 | 0x2001f318 |
| 35 | IRQ3 | `0x200684e8|0x200684c4` | irq3_pdv_fail_isr / irq3_pdv_wake_isr | 0x18 | 0x200686ac |
| 37 | IRQ5 | `0x20068920` | irq5_pwrk_isr | 0x10 | 0x20068a84 |
| 38 | IRQ6 | `0x200687c4` | irq6_vbus_isr | 0x18 | 0x200688f8 |
| 41 | DMAINT0 | `0x2006c4e8` | dmaint0_fpga_bulk_isr | 0x18 | 0x2006c638 |
| 42 | DMAINT1 | `0x20103098` | dmaint1_scope_isr | 0x18 | 0x20103104 |
| 47 | DMAINT6 | `0x2006c508` | dmaint6_fpga_copy_isr | 0x18 | 0x2006c69c |
| 48 | DMAINT7 | `0x201073e4` | dmaint7_sdhi_isr | 0x18 | 0x20107e20 |
| 51 | DMAINT10 | `0x20102660` | dmaint10_p10bus_isr | 0x18 | 0x201026fc |
| 54 | DMAINT13 | `0x2020c20c` | dmaint13_rspi0_rx_isr | 0x18 | 0x2020c7ec |
| 56 | DMAINT15 | `0x20104528` | dmaint15_subcpu_tx_isr | 0x18 | 0x20104964 |
| 78 | GR3_VLINE0 | `VDC5 driver ISR (table 0x20313894)` |  | 0x20 | 0x20180648 |
| 102 | GR3_VLINE1 | `VDC5 driver ISR (table 0x20313894)` |  | 0x20 | 0x201806a0 |
| 130 | INT0 | `0x20181ae8` | openvg_isr | 0x30 | 0x20181b38 |
| 131 | INT1 | `0x20181ae8` | openvg_isr | 0x30 | 0x20181b44 |
| 132 | INT2 | `0x20181ae8` | openvg_isr | 0x30 | 0x20181b50 |
| 133 | INT3 | `0x20181ae8` | openvg_isr | 0x30 | 0x20181b5c |
| 134 | OSTM0TINT | `0x200059b8` | rtx_os_tick_handler | 0xf0 (set by RTX) | 0x20106eb0 |
| 146 | TGI1A | `callback (arg)` |  | 0x18 | 0x200fbd00 |
| 147 | TGI1B | `callback (arg)` |  | 0x18 | 0x200fbcb0 |
| 154 | TGI3A | `0x20005c74` | mtu2_tgi3a_tick_isr | 0x18 | 0x20005de0 |
| 156 | TGI3C | `0x20021e08` | civ_usb_udbsy_tgi3c_isr | 0x0 | 0x20020b64 |
| 157 | TGI3D | `0x202e56a8` | civ_remote_cbsy_tgi3d_isr | 0x8 | 0x2001f35c |
| 159 | TGI4A | `0x20104168` | subcpu_tgi4a_isr | 0x18 | 0x201049c0 |
| 161 | TGI4C | `0x200fc62c` | fpgaq_tgi4c_isr | 0x18 | 0x200fc6b8 |
| 189 | INTIICTEI0 | `0x2004f2c0` | riic0_tei_isr | 0x18 | 0x2004fb44 |
| 190 | INTIICRI0 | `0x2004f330` | riic0_rxi_isr | 0x18 | 0x2004fb70 |
| 191 | INTIICTI0 | `0x2004f1f4` | riic0_txi_isr | 0x18 | 0x2004fb18 |
| 192 | INTIICSPI0 | `0x2004f1a0` | riic0_spi_isr | 0x18 | 0x2004fbc8 |
| 193 | INTIICSTI0 | `0x2004f12c` | riic0_sti_isr | 0x18 | 0x2004fb9c |
| 194 | INTIICNAKI0 | `0x2004f3e4` | riic0_naki_isr | 0x18 | 0x2004fbf4 |
| 197 | INTIICTEI1 | `0x200cac5c` | riic1_tei_isr | 0x18 | 0x200caff4 |
| 198 | INTIICRI1 | `0x200cab9c` | riic1_rxi_isr | 0x18 | 0x200cb020 |
| 199 | INTIICTI1 | `0x200cacdc` | riic1_txi_isr | 0x18 | 0x200cafc8 |
| 200 | INTIICSPI1 | `0x200caad0` | riic1_sti_isr | 0x18 | 0x200cb078 |
| 201 | INTIICSTI1 | `0x200cab30` | riic1_sti1_isr | 0x18 | 0x200cb04c |
| 202 | INTIICNAKI1 | `0x200caa90` | riic1_naki_isr | 0x18 | 0x200cb0a4 |
| 221 | BRI0 | `0x200208a4` | civ_usb_scif0_rxi_isr | 0x8 | 0x20020a70 |
| 222 | ERI0 | `0x200208a4` | civ_usb_scif0_rxi_isr | 0x8 | 0x20020a98 |
| 223 | RXI0 | `0x200208a4` | civ_usb_scif0_rxi_isr | 0x8 | 0x20020a48 |
| 224 | TXI0 | `0x20020500` | civ_usb_scif0_txi_isr | 0x8 | 0x20020ac0 |
| 225 | BRI1 | `0x20030d88` | serial_b_scif1_rxi_isr | 0x10 | 0x20030eec |
| 226 | ERI1 | `0x20030d88` | serial_b_scif1_rxi_isr | 0x10 | 0x20030f20 |
| 227 | RXI1 | `0x20030d88` | serial_b_scif1_rxi_isr | 0x10 | 0x20030ec0 |
| 228 | TXI1 | `0x20212728` | serial_b_scif1_txi_isr | 0x10 | 0x20030f44 |
| 229 | BRI2 | `0x2001efa4` | civ_remote_scif2_rxi_isr | 0x18 | 0x2001f150 |
| 230 | ERI2 | `0x2001efa4` | civ_remote_scif2_rxi_isr | 0x18 | 0x2001f180 |
| 231 | RXI2 | `0x2001efa4` | civ_remote_scif2_rxi_isr | 0x18 | 0x2001f120 |
| 232 | TXI2 | `0x2001eb88` | civ_remote_scif2_txi_isr | 0x18 | 0x2001f38c |
| 235 | RXI3 | `0x201045c8` | subcpu_scif3_rxi_isr | 0x18 | 0x201048d8 |
| 237 | BRI4 | `0x2007b684` | front_scif4_rxi_isr | 0x10 | 0x2007bb30 |
| 238 | ERI4 | `0x2007b684` | front_scif4_rxi_isr | 0x10 | 0x2007bb60 |
| 239 | RXI4 | `0x2007b684` | front_scif4_rxi_isr | 0x10 | 0x2007bad0 |
| 240 | TXI4 | `0x2007b84c` | front_scif4_txi_isr | 0x10 | 0x2007bb00 |
| 241 | BRI5 | `0x20030968` | data_scif5_rxi_isr | 0x10 | 0x2001dbf4, 0x20030b48 |
| 242 | ERI5 | `0x20030968` | data_scif5_rxi_isr | 0x10 | 0x2001dc1c, 0x20030b74 |
| 243 | RXI5 | `0x20030968` | data_scif5_rxi_isr | 0x10 | 0x2001dbcc, 0x20030b1c |
| 244 | TXI5 | `0x20030860` | data_scif5_txi_isr | 0x10 | 0x2001dc44, 0x20030ba0 |
| 247 | RXI6 | `0x2022da3c` | sync_scif6_rxi_isr | 0x0 | 0x2022dd18 |
| 248 | TXI6 | `0x2022dafc` | sync_scif6_txi_isr | 0x0 | 0x2022dd40 |
| 271 | SPRI0 | `0x2020bd40` | rspi0_spri_isr | 0x18 | 0x2020c790 |
| 302 | SDHI0_3 | `0x201073dc` | sdhi0_card_isr | 0x18 | 0x20107e78 |
| 303 | SDHI0_0 | `0x201073dc` | sdhi0_card_isr | 0x18 | 0x20107e58 |
| 304 | SDHI0_1 | `0x201073d4` | sdhi0_sdio_isr | 0x18 | 0x20107e98 |
| 359 | ETHERI | `0x201fb180` | etheri_isr | 0x18 | 0x201fb3b4 |

What each handler does:

- **0 SGI0 -> 0x20005954**: RTX deferred context switch (the Cortex-A port's PendSV). [I]
- **32 IRQ0 (P4_8 UDBSY falling) -> `civ_usb_udbsy_irq0_isr`**: masks IRQ0, sets TGRC_3 =
  TCNT_3 + 0x260 (19 us) and enables TGI3C. **156 TGI3C -> `civ_usb_udbsy_tgi3c_isr`** then
  samples P4_8 until the USB CI-V line has been quiet long enough to transmit. [C]
- **34 IRQ2 (P3_0 CBSY falling) -> `civ_remote_cbsy_irq2_isr`**: in standby (power state 3) it
  checks P4_11 and wakes; otherwise it masks IRQ2 and starts TGRD_3 = TCNT_3 + 0xf00 (120 us).
  **157 TGI3D -> `civ_remote_cbsy_tgi3d_isr`** re-arms in 120 us steps and samples P3_0. Together
  they are the [REMOTE] bus-idle and collision timer. [C]
- **35 IRQ3 (P4_11 PDV, low level)**: `irq3_pdv_arm(arg)` installs `irq3_pdv_fail_isr`
  (0x200684e8: mask, clear and **watchdog reset now**) when arg != 0, otherwise
  `irq3_pdv_wake_isr` (0x200684c4: mask and clear, used as a standby wake source). [C] The sense
  follows arg: arg != 0 sets ICR1 IRQ3S = 00 (low level); arg = 0 sets 10 (rising edge), and
  `system_standby` then rewrites IRQ3S to 00 after calling `irq3_pdv_arm(0)`, so in standby it is
  low-level as section 10 says. [C, verifier]
- **37 IRQ5 (P1_5 PWRK falling) -> `irq5_pwrk_isr`**: power-on press detection in standby (gate
  5). [C]
- **38 IRQ6 (P1_6 VBUS falling) -> `irq6_vbus_isr`**: drives P8_12 = NOT P1_6 unless 0x2041065e
  is set. It switches something when USB VBUS comes or goes; the P8_12 net is [U].
- **41 DMAINT0 -> `dmaint0_fpga_bulk_isr`**: ch0 CLRTC, then starts ch6 by software trigger. [C]
- **42 DMAINT1 -> `dmaint1_scope_isr`**: ch1 done (one 475-point scope sweep), flag
  0x20410a05 = 4. [C]
- **47 DMAINT6 -> `dmaint6_fpga_copy_isr`**: ch6 CLRTC, starts ch10, and writes CS1 +4 = 0x55
  (ack to the FPGA). [C]
- **48 DMAINT7 -> `dmaint7_sdhi_isr`**: SD DMA done, signals an RTX event. [C]
- **51 DMAINT10 -> `dmaint10_p10bus_isr`**: port-10 word sent: stops MTU2 ch2, deselects (CPLD
  +0xe = 0) and runs the next queued job. [C]
- **54 DMAINT13 -> `dmaint13_rspi0_rx_isr`**: DV-DSP frame received. [C]
- **56 DMAINT15 -> `dmaint15_subcpu_tx_isr`**: SCIF3 block sent. [C]
- **78/102 GR3_VLINE0/1 -> VDC5 driver ISRs** from the Renesas table at 0x20313894, registered by
  `vdc5_vline_irq_setup` (0x201805f0) for display channels 0 and 1. [C]
- **130-133 OpenVG INT0-3 -> `openvg_isr`**: calls one stored callback (0x20410d58). [C]
- **134 OSTM0 -> `rtx_os_tick_handler`**: 1 ms RTX tick (CMP 32000 at 32 MHz). [C]
- **146/147 TGI1A/B -> caller-supplied callbacks** (`mtu2_ch1_arm_callback` 0x200fbbf4, delay
  8000 counts). Three callers use them. [C for the mechanism, U for the users]
- **154 TGI3A -> `mtu2_tgi3a_tick_isr`**: the 250 us system tick (section 1). [C]
- **159 TGI4A -> `subcpu_tgi4a_isr`**: sub-CPU link turnaround and timeout. [C]
- **161 TGI4C -> `fpgaq_tgi4c_isr`**: paces the FPGA/port-10 job queue at 0x204b72c0. [C]
- **189-194 RIIC0 -> EEPROM state machine** (STI sends the device address, TXI the word
  address and data, TEI restart or stop, RXI reads, SPI ends, NAKI retries). [C]
- **197-202 RIIC1 -> RTC (RX-8803 at 0x32) state machine**, same structure. [C]
- **221-224 SCIF0 -> USB (A) CI-V** RX (BRI/ERI/RXI share one handler) and TX. [C]
- **225-228 SCIF1 -> USB (B) serial port** (second CP2102N port). [C for the pins; I for the use]
- **229-232 SCIF2 -> [REMOTE] CI-V**. [C]
- **235 RXI3 -> `subcpu_scif3_rxi_isr`**: FC/FE/FF-framed reply bytes from the sub CPU.
  BRI3/ERI3/TXI3 (233/234/236) are not registered; the polled updater disables them. [C]
- **237-240 SCIF4 -> front unit** (FE..FD register frames). [C]
- **241-244 SCIF5 -> DATA jack**. The RX and TX handlers branch on `serial_function_mode`
  (settings byte 0x204811ab+0xa5): mode 2 and mode 4 go to other protocol handlers (0x2021df54,
  0x2001df3c / 0x2001eabc), mode 5 to 0x2021dfac. Two separate opens (0x2001db68 and 0x200309c0)
  register the same handlers. [C for the dispatch; U for what each mode is]
- **247/248 SCIF6 -> clocked-synchronous serial module**: RX into a 5000-byte ring at
  0x20669638, TX 8 bytes per interrupt. Its peer is [U] (section 7).
- **271 SPRI0 -> `rspi0_spri_isr`**: byte-mode poll of the DV DSP; a length byte hands the frame
  to DMA ch13/14. [C]
- **302/303 SDHI0_3/SDHI0_0 -> `sdhi0_card_isr`** (card detect and access), **304 SDHI0_1 ->
  `sdhi0_sdio_isr`**: both go into the Renesas SD driver (0x202dc078 / 0x202e078c). [C]
- **359 ETHERI -> `etheri_isr`**: EESR & EESIPR dispatch: RX/TX frames, errors, ECSR link. [C]

Interrupt lines that are wired but **not** in the table [C]:

- **IRQ4 (P1_4, RTC /INT, falling edge)**: armed by `irq4_rtc_arm` and polled through IRQRR bit 4
  (`irq4_rtc_poll` 0x200cb2b4) from the main loop. GIC 36 is only ever disabled.
- **IRQ3 at power-off**: standby leaves IRQ3 low-level for the wake path.
- **BRI3/ERI3/TXI3 (233/234/236)**: disabled in `subcpu_upd_irqs_off`.
- Every DMA channel except 0, 1, 6, 7, 10, 13 and 15 is polled (CHSTAT), never interrupt-driven:
  the audio channels run from the tick.

## 4. Peripheral-use table

"Driver" lists the entry points; section 10 lists every function.

| Block | Base | Clock (STBCR bit) | Use on the IC-9700 | Driver |
|---|---|---|---|---|
| GIC | 0xE8201000/0xE8202000 | - | interrupts, section 2 | 0x20105bc0-0x20106060 [C] |
| INTC ext | 0xFCFEF800 | - | IRQ0 UDBSY, IRQ2 CBSY, IRQ3 PDV, IRQ4 RTC, IRQ5 PWRK, IRQ6 VBUS | 0x200686d4-0x20068aac, 0x200ca5d0 [C] |
| OSTM0 | 0xFCFEC000 | STBCR5.MSTP51 | RTX 1 ms tick | `os_tick_init` 0x20106d60 [C] |
| OSTM1 | 0xFCFEC400 | STBCR5.MSTP50 | free-running 32 MHz delay counter (power key, PDV wait, delay_us) | 0x20005ae4-0x20005b90 [C] |
| MTU2 ch0 | 0xFCFF0300 | STBCR3.MSTP33 | six one-shot software timeouts A..F, 2 MHz (P0/16) | 0x20005e28-0x20006104 [C] |
| MTU2 ch1 | 0xFCFF0380 | " | two callback timers (TGI1A/B) | 0x200fbb00, 0x200fbbf4 [C] |
| MTU2 ch2 | 0xFCFF0000 | " | DMA pacing for the port-10 bus (TGRA_2=12, clear on match) | 0x2010237c [C] |
| MTU2 ch3 | 0xFCFF0200 | " | A: 250 us tick; C: USB CI-V busy timer; D: [REMOTE] CI-V busy timer | 0x20005d80, 0x20021e08, 0x202e56a8 [C] |
| MTU2 ch4 | 0xFCFF0200 | " | A: sub-CPU link timeouts; C: FPGA job-queue pacing; free-running at 32 MHz | 0x20006114, 0x201042ec, 0x200fc5f4 [C] |
| WDT | 0xFCFE0000 | - | software reset (watchdog), standby-exit oscillator settling | 0x20068420, 0x20068478, 0x20068aac [C] |
| CPG | 0xFCFE0010.. | - | module stop bits, STBCR1 software standby, FRQCR CKIO, SYSCR2 RAM write-protect | many [C] |
| PL310 | 0x3FFFF000 | - | L2 cache; POWER_CTRL around standby | 0x20106c10-0x20106d24 [C] |
| BSC | 0x3FFFC000 | - | CS1 FPGA, CS2 CPLD, CS3 SDRAM | 0x200ffee0, 0x200fff00 [C] |
| AXI bus | 0xFCFE1A10-1C | - | AXIBUSCTL3-6 written once at init | 0x200fff00 [C] |
| DMAC | 0xE8200000 | - | 11 channels, section 5 | [C] |
| SCIF0 | 0xE8007000 | STBCR4.MSTP47 | CI-V USB (A) | 0x200209bc.. [C] |
| SCIF1 | 0xE8007800 | STBCR4.MSTP46 | USB (B) serial on P4_12/P4_13 (UDTXD2/UDRXD2) | 0x20030fb8, 0x20030da8 [C for the pins, I for the use] |
| SCIF2 | 0xE8008000 | STBCR4.MSTP45 | CI-V [REMOTE] | 0x2001f1e0.. [C] |
| SCIF3 | 0xE8008800 | STBCR4.MSTP44 | sub CPU, clock-synchronous, ~2 Mbit/s, DMA TX | 0x201047e0.. [C] |
| SCIF4 | 0xE8009000 | STBCR4.MSTP43 | front unit, 38400 8N1 | 0x2007b8fc.. [C] |
| SCIF5 | 0xE8009800 | STBCR4.MSTP42 | (a) DATA jack on P8_11/P8_13 (DRXD/DTXD), async; (b) clock-sync TX on P11_9/P11_10 | 0x20030c18, 0x2022ddd8 [C for the pins, I for the uses] |
| SCIF6 | 0xE800A000 | STBCR4.MSTP41 | clock-synchronous link on P11_0-2 (SCK6/TxD6/RxD6) | 0x2022dc24.. [C; peer U] |
| SCIF7, SCIM0/1 | - | - | unused (only in the pointer table 0x203135e8) | [C] |
| RSPI0 | 0xE800C800 | STBCR10.MSTP107 | DV DSP link, 1 MHz master, DMA ch13/14 | 0x2020c67c.. [C] |
| RSPI1-4 | - | - | unused (no literal, no clock enable) | [C] |
| RIIC0 | 0xFCFEE000 | STBCR9.MSTP97 | EEPROMs IC191/IC192 (0x50-0x53), writes; reads are bit-banged on P1_0/P1_1 | 0x2004f8cc.. [C] |
| RIIC1 | 0xFCFEE400 | STBCR9.MSTP96 | RTC RX-8803 (0x32) | 0x200cad84.. [C] |
| RIIC2/3 | - | - | unused | [C] |
| SSIF0/1/3/4/5 | 0xE820B000+n*0x800 | STBCR11 0x37 | audio, slaves of the FPGA, all on SSIF0's clocks | audio-path.md, 0x200e5a3c [C] |
| SCUX (CIM only) | 0xE8209700 | STBCR8.MSTP81 | only SWRSR_CIM and SSIPMD_CIM = 0x4501 (pin sharing); no sample-rate conversion | 0x200e5a3c [C] |
| ADC | 0xE8005800 | STBCR3.MSTP31 + STBCR6.MSTP67 | continuous scan of AN0-7: PA sensors | 0x200fb994, 0x201018bc [C] |
| PWM (motor-control timer) | 0xFCFF50E0 | STBCR3.MSTP30 | PWM1A on P8_8 (net STBDV): LCD backlight [I] | 0x2005579c [C for the registers] |
| SPIBSC0 | 0x3FEFA000 | - | boot flash (XIP 0x18000000), program/erase for updates | 0x2005b5e8-0x2005f7b4 [C] |
| SPIBSC1 | 0x3FEFB000 | STBCR9.MSTP92 | second flash IC331 (FPGA/DSP images), on P2_0/1/4/5 | 0x2005be40, 0x20100e48 [C] |
| SDHI0 | 0xE804E000 | STBCR12 | SD card (Renesas SD driver), DMA ch7 | 0x20107064.., 0x202dc078 [C] |
| ETHER | 0xE8203000 | STBCR7.MSTP74 | LAN (LAN8710A, MII) | 0x201faf18, 0x201fb1e8 [C] |
| VDC5 ch0 (+ch1) | 0xFCFF7400 / 0xFCFF9400 | STBCR9.MSTP91/90 | LCD; both channels are clocked and both VLINE IRQs registered | Renesas VDC5 driver 0x2010b000-0x20111000 [C] |
| OpenVG | 0xE8102000 | STBCR10.MSTP100 | 2D graphics | 0x20181938.. [C] |
| CS1 | 0x04000000 | - | FPGA register window, FIFO (DMA ch0), scope units (DMA ch1) | gate 17, 0x200fc814.. [C] |
| CS2 | 0x08000000 | - | CPLD register file | section 8 [C] |
| USB0/USB1, SDHI1, MMC, CAN, LIN, IEBus, SPDIF, CEU, JCU, ROMDEC, SCI | - | - | **unused**: no literal, no clock enable | [C] |

## 5. DMA channels

DMAC at 0xE8200000 (ch0-7) and 0xE8200400 (ch8-15), DMARS at 0xFCFE1000. `dmac_set_round_robin`
(0x200ec604) sets DCTRL0_7 = DCTRL8_15 = 1 (round-robin). CHCFG fields: SEL[2:0], REQD 3, LOEN 4,
HIEN 5, LVL 6, AM 8-10, SDS 12-15, DDS 16-19, SAD 20, DAD 21, TM 22, DEM 24, RSEL 28, RSW 29,
REN 30, DMS 31 [upper labels corrected per RZ/A1H manual R01UH0403EJ0700 §9.4.8-9; they were
previously shifted one bit high — static analysis 2026-11-30].

| Ch | Source -> destination | Trigger | CHCFG | Size | Owner / IRQ | Tag |
|---|---|---|---|---|---|---|
| 0 | CS1 0x04000000 (fixed, 128-bit) -> RAM 0x204671e0 | **external DREQ0 on P1_8**, rising edge | 0x00574220 | 40000 B | `fpga_bulk_dma_init` 0x2006c538; DMAINT0 starts ch6 | C |
| 1 | CS1 scope unit +0x40 (incrementing) -> 0x204b7c00 | auto request (software start) | 0x00422401 | 0x1dc B | `scope_unit_poll` 0x20103134; DMAINT1 | C |
| 2 | - | - | - | - | unused | C |
| 3 | SSIF0 RX (SSIFRDR0) -> 0x204ab8c0/0x204abb00 | DMARS1 low 0xe2 | 0x61122263 | 0x240 x2 | audio, polled | C |
| 4 | 0x204abd40/0x204abf80 -> SSIF0 TX | DMARS2 low 0xe1 | 0x6122226c | 0x240 x2 | audio | C |
| 5 | SSIF1 RX -> 0x204ac1c0/0x204ac400 | 0xe6 | 0x61122265 | 0x240 x2 | audio | C |
| 6 | RAM 0x204671e0 -> SDRAM 0x0c2d99c0 | software (from DMAINT0) | 0x00455406 | 40000 B | DMAINT6 starts ch10, acks the FPGA | C |
| 7 | SDHI0 <-> RAM (register-set swap) | DMARS3 high (SDHI0, MID 0x30) | per transfer | per transfer | Renesas SD driver; DMAINT7 | C |
| 8 | SSIF3 RX -> 0x204ac640/.. | 0xee | 0x61122260 | 0x240 x2 | audio | C |
| 9 | 0x204acac0/.. -> SSIF3 TX | 0xed | 0x61222269 | 0x240 x2 | audio | C |
| 10 | RAM 0x204b7660 -> **GPIO PSR10** (fixed) | DMARS5 low 0x4b = **TGIA_2** (MTU2 ch2) | 0x00222162 | 4-byte words | port-10 bus; DMAINT10 | C |
| 11 | SSIF4 RX -> 0x204acf40/.. | 0xf3 | 0x61122263 | 0x240 x2 | audio | C |
| 12 | SSIF5 RX -> 0x204ad3c0/.. | 0xf6 | 0x61122264 | 0x240 x2 | audio | C |
| 13 | RSPI0 SPDR -> 0x206643a0 | DMARS6 high 0x122 (RSPI0 SPRI0), set per transfer by `rspi0_dma_send` (rspi0_init clears it) | 0x00100265 | frame length | DV DSP RX; DMAINT13 | C |
| 14 | 0x20664320 (or 0xff fill at 0x203c7820) -> SPDR | DMARS7 low 0x121 (RSPI0 SPTI0), set once in `rspi0_init` | 0x0020026e | frame length | DV DSP TX | C |
| 15 | 0x204b8020 -> SCIF3 SCFTDR | DMARS7 high 0x6d (TXI3) | 0x0020026f | block length | sub CPU TX; DMAINT15 | C |

Correction (2026-11-30): ch0's CHCFG 0x00574220 is BLOCK mode (TM=1) with REN=0,
so one DREQ0 transfers the whole 40000 bytes once, with no re-arm — a single block per power-on,
not per-beat handshakes. The 0->6 copy runs once into a buffer (0x204671e0 -> SDRAM 0x0c2d99c0)
whose CS1 +0x000 source is **ARM scratch RAM** (so it reads back ARM scratch halfwords, not a live
FPGA data stream; the +4/+8 fields are scratch markers, not Nios acks) [OHS 611]. Port-10 register
traffic is **not** paced by this chain; it runs on
the normal path (0x20102628 -> 0x201023a8). The earlier "0->6->10 chain paces port-10 to the FPGA
block cadence" reading was wrong (it assumed REN=1 re-arming). What the one 40000-byte block is
remains [U]; see the scope study.

## 6. Timers

- **OSTM0**: interval mode, CMP = 32000 at P0φ = 32 MHz, so 1 ms; the RTX tick (GIC 134). [C]
- **OSTM1**: free-running compare mode at 32 MHz. `ostm1_elapsed_us(us)` compares CNT with
  us*32 (doubles 32e6/1e6 in the image). Used for the power-key 10 ms/90 ms timing, the reset-time
  PDV wait (0x155cc00 counts = 0.7 s) and `delay_us`. [C]
- **MTU2** (P0φ 32 MHz) [C]:
  - ch0, TCR=2 (P0/16, 0.5 us/count, wraps at 32.8 ms): six one-shot compare timeouts A-F, each
    with an owner byte at 0x20410000+n. `arm_x(n)` sets TGRx = TCNT+n and clears the flag, and
    callers poll TSR_0/TSR2_0. Known users: A, the SSIF word-select wait (2000 counts = 1 ms,
    audio-path.md); B, the power-off sequence; E, the CPLD poll; F, CPLD key writes (front-panel.md).
  - ch1: two callback timers TGI1A/TGI1B (8000 counts after arming).
  - ch2: TCR=0x20 (clear on TGRA, P0/1), TGRA=12, so a request every 13 clocks = 2.46 MHz, used
    only as the DMA request for ch10.
  - ch3, P0/1 free-running: TGRA tick every 8000 counts = **250 us** (GIC 154); TGRC USB CI-V
    busy timer (0x260 = 19 us); TGRD [REMOTE] CI-V busy timer (0xf00 = 120 us).
  - ch4, P0/1 free-running: TGRA sub-CPU link (e.g. +0x640 = 50 us); TGRC FPGA job pacing.
- **WDT** [C]:
  - `wdt_reset_protect_ram` (0x20068420): IRQs off; SYSCR2 = 0xef (VRAMWE4 = 0: write-protects
    large-RAM page 4, 0x20800000-0x209FFFFF); WRCSR = 0x5a5f (RSTE: reset on overflow); WTCNT =
    0xfe; WTCSR = watchdog mode, CKS = 7, started; spins. Overflow in about 2 ms.
  - `wdt_reset_now` (0x20068478): the same without the SYSCR2 write.
  - `system_early_init` reads WRCSR to tell a watchdog reset from a power-on (auto power-on after
    an update, gate 21).
  - In standby, WTCSR = 0xa518/0xa51e with WTCNT = 0x5ab1 sets the oscillator-settling time for
    the exit from software standby.
- The page-4 write protect before a deliberate reset is [I] as to purpose: presumably it
  preserves something there across the reset from stray DMA (or from the reset path itself).
  What lives in 0x20800000+ is [U].

## 7. Serial ports in detail

`scif_set_baud(is_scif, ch, idx)` (0x200fba90) writes SCSMR and SCBRR from a table: index 0-5 =
4800, 9600, 19200, 38400, 57600 and 115200 (BRR 0x67 with CKS=1, 0xcf, 0x67, 0x33, 0x22, 0x10 at
P1φ = 64 MHz; 115200 comes out 2.1 % fast, 57600 0.8 % slow). [C for the table; P1φ = 64 MHz is
I, from P0φ = 32 MHz]

| Port | Pins (alt fn) | Mode | Speed | IRQs (prio) | Use |
|---|---|---|---|---|---|
| SCIF0 | not set by the driver (see note) | async | table; 9600 default (BRR 0xcf) | 221-224 (8) | CI-V USB (A), busy P4_8 / IRQ0 |
| SCIF1 | P4_12 TxD1, P4_13 RxD1 (alt 7) | async, FIFO 0x36 | table | 225-228 (0x10) | USB (B) port: UDTXD2/UDRXD2 [I] |
| SCIF2 | P3_1 TxD2, P3_2 RxD2 (alt 4) | async | table | 229-232 (0x18) | CI-V [REMOTE], busy P3_0 / IRQ2; P11_3 driven low while sending [I] |
| SCIF3 | P5_2 SCK3, P5_4 RxD3 (alt 5); P5_3 TxD3 used as a GPIO | clock-sync, SMR 0x80 | BRR 7 = ~2 Mbit/s | 235, DMAINT15, TGI4A (0x18) | sub CPU, handshake P0_5 SCACK / P5_5 SCTRG |
| SCIF4 | P5_0 TxD4, P5_1 RxD4 (alt 5) | async | 38400 (BRR 0x33) | 237-240 (0x10) | front unit (LRXD) |
| SCIF5 | P8_11 RxD5, P8_13 TxD5 (alt 5) | async | table | 241-244 (0x10) | DATA jack (DRXD/DTXD) |
| SCIF5 (2nd) | P11_9 SCK5, P11_10 TxD5 (alt 3) | clock-sync TX | BRR 0xcf | polled | [U] peer |
| SCIF6 | P11_0 SCK6, P11_1 TxD6, P11_2 RxD6 (alt 4) | clock-sync, SMR 0x80 | [U] | 247/248 (0) | [U] peer; 5000-byte RX ring |

Note on SCIF0's pins: no function in the image puts SCIF0's TxD0/RxD0 into alternative mode
through a literal. P4_9 (net UDTXD1; alt 7 = TxD0) and P4_10 (alt 7 = RxD0) are left as port
inputs by `board_gpio_defaults_off`. Either a table-driven or computed write that the scanner
missed selects them, or the USB (A) bridge sits on other pins. [U] The emulator does not model
pin multiplexing, so this does not affect it.

The RSPI0 link: SPBR = 3 and SPCMD0 = 0xe78c (BRDV = 3, 8-bit, SSL negate and delays enabled)
give 64 MHz/(2·4·8) = **1 MHz**, master, SSL00 on P2_13, MOSI0 P2_14 (DSP_SO), MISO0 P2_15
(DSP_SI). Idle polling is SPCR = 0xe8 (SPRIE|SPE|SPTIE|MSTR) with a dummy 0xff. [C]

The RIIC buses: RIIC0 ICMR1 = 0x10 (CKS = 1: P0φ/2 = 16 MHz), ICBRH = 0x12, ICBRL = 0x17, about
16 MHz/(19+24), roughly 370 kHz less rise and fall time (400 kHz fast mode); ICFER = 0x32, own
address 0x50 (SARL0 = 0xa0) unused. RIIC1 uses the same ICBRL. Device addresses: EEPROMs
0x50-0x53 (address bits 16-17 in the device byte, gate 22); RTC 0x32 (bytes 0x64/0x65). [C for
the registers; I for the rate]

## 8. External bus: CS1 FPGA and CS2 CPLD

BSC [C]: CS1BCR = 0x14890c00, CS1WCR = 0x000401c1 (FPGA, 32-bit); CS2BCR = 0x12490a00, CS2WCR =
0x140 (CPLD, 16-bit bus, registers on even offsets, gate 10); CS3 SDRAM CS3BCR = 0x4c00, CS3WCR =
0x2492, SDCR = 0x808, RTCOR = 0xfa (key 0xa55a); P1_13 = WAIT (RZ_WAIT). The main image
programs CS3 again (`bsc_cs2_cs3_sdram_init` 0x200fff00), although the bootstrap already did.

CS1 accesses found (beyond gate 17) [C]:

| Offset | Access | By | Meaning |
|---|---|---|---|
| +0x0 | DMA ch0 source (128-bit reads) | `fpga_bulk_dma_init` | FIFO drained on DREQ0 |
| +0x4 | 16-bit write 0x55 | `dmaint6_fpga_copy_isr` | block acknowledge |
| +0x8 | 16-bit write 0x5501 | end of `fpga_bulk_dma_init` | enable or start bulk stream [I] |
| +0x400.. | bus reads | `fpga_shadow_read_group` | register shadow (gate 17) |
| +0x600, +0x738, +0x73c | writes | 0x200fd374, 0x200fce44 | +0x738 mode/TX register (gate 23) |
| +0x7ec, +0x7f0 | reads | `fpga_identity_check`, `fpga_version_format` | "Icom", version |
| +0x800 + n·0x400 | +0x10 status, +0x40 DMA ch1 source | `scope_unit_poll` | scope units |

CS2 (CPLD) register map as the firmware uses it [C for the accesses, I for the meanings]:

| Offset | Bits used | Functions | Meaning |
|---|---|---|---|
| +0x0 | bit 3 set (no-DV), bit 4 set/clear (poll strobe), bit 5 set (DV-DSP reset), whole-byte writes | 0x2020c878, 0x201050e8/0x20105440, 0x2020c850, `cpld_key_write`, defaults 0x10 | control |
| +0x2 | bit 0 (FPGA config), bit 1 (LCD), bit 3 / bit 4 (power on/off), whole byte; nCONFIG (gate 8) | 0x2005bf54, 0x2017f850, 0x2006b068, 0x2006bdf0, 0x20068dbc, defaults 0x10 | control 2 |
| +0x4 | bit 0, bit 1 (poll result), bit 2, bit 3 (sampled by the TGI1 timers) | 0x200ff70c, 0x201050e8, 0x200fbbf4, 0x200fbf3c/80 | status |
| +0x6 | bit 5 | 0x20105a04 | status |
| +0x8 | bits 1, 2 (nSTATUS/CONF_DONE/INIT_DONE, gate 8) | 0x200ff900, `fpga_configure` | FPGA config status |
| +0xa | bit 0, bit 1 (DV-DSP request line) | 0x20210e3c, `dvdsp_init_step` | DV DSP |
| +0xc | bit 7 (configuration data phase) | 0x2005bf54, 0x20100dfc | FPGA config |
| +0xe | 0, 1, 4, ... chip select for the port-10 bus | p10bus_* | serial-bus chip select |

**Port-10 serial bus** (`p10bus_encode_bits` 0x20102468) [C]. Each data bit is two PSR10 words:
`0x30000000 | bit<<13` (P10_12 = 0, P10_13 = bit) and then `0x10001000` (P10_12 = 1). After the
last bit come `0x30000000` (clock and data low), `0x80008000` (P10_15 high) and `0x80000000`
(P10_15 low). So it is clock on rising edge, MSB first, latch on a P10_15 pulse. Word lengths are
8, 16 or 12 bits (`p10bus_build_frame`). At 2.46 M words/s the bit clock is about 1.23 MHz. Nets:
P10_12 MCK, P10_15 RZ_STB (svc), P10_13 [U]. The masked PSR writes leave the Ethernet pins on
P10_0-11 untouched.

## 9. GPIO pin map

Columns: alternative function from PMC/PFC/PFCE/PFCAE as set by the code; direction; firmware use;
the net from the service manual (ball in brackets; [I]). Pins not listed are not touched outside
the bulk default writes.

| Pin | Function as set | Firmware use | Net (svc) |
|---|---|---|---|
| P0_4 | in | input buffer enabled at power-on (PIBC0 0x30); use [U] | ? (AB9) |
| P0_5 | in | sub-CPU ready/ack, read by subcpu_send_block | SCACK |
| P1_0 | alt1 RIIC0SCL / bit-bang | EEPROM SCL; bit-banged for synchronous reads | ECK (A19) |
| P1_1 | alt1 RIIC0SDA / bit-bang | EEPROM SDA (PPR1 bit 1 sampled) | EDT (C17) |
| P1_2 | in (port) | RTC SCL net, left as a port input [U: RIIC1 pins not muxed by any found code] | RTC_SCL (B18) |
| P1_3 | (port) | RTC SDA net [U] | RTC_SDA (A18) |
| P1_4 | alt4 IRQ4 | RTC 1 Hz /INT, falling edge, polled via IRQRR.4 | RTC_IRQ (B17) |
| P1_5 | alt4 IRQ5 | power key, falling edge, also read as a port | PWRK (C16) |
| P1_6 | alt4 IRQ6 | USB VBUS detect, falling edge; drives P8_12 | VBUS (A17) |
| P1_8 | alt4 DREQ0 | FPGA FIFO DMA request for ch0 | ? (AA17) |
| P1_9 | alt1 AN1 | PA drain voltage | VDL_ (AB18) |
| P1_10 | alt1 AN2 | PA drain current | IDL_ (Y17) |
| P1_11 | alt1 AN3 | forward power | FORL_ (AA18) |
| P1_12 | alt1 AN4 | reflected power | REFL_ (AB19) |
| P1_13 | alt4 WAIT | external-bus WAIT | RZ_WAIT (Y18) |
| P1_14 | alt1 AN6 | ALC level | ALCL_ (AA19) |
| P2_0 | alt4 SPBIO00_1 | SPIBSC1 data 0 (IC331) | ? (L21) |
| P2_1 | alt4 SPBIO10_1 | SPIBSC1 data 1 | RBT_DI (K22) |
| P2_2 | out | power hold / supply switch, cleared at power-off | PWRS |
| P2_4 | alt5 SPBCLK_1 / out | SPIBSC1 clock; also driven as a GPIO by 0x2005bdc4 | ? (F19) |
| P2_5 | alt5 SPBSSL_1 | SPIBSC1 chip select | ? (E22) |
| P2_6 | alt4 SSIRxD5 | SSIF5 RX data (DX_FMT) | DX_FMT (E20) |
| P2_8 | alt4 SSISCK0 | audio bit clock from the FPGA, shared by all SSIFs | ? (D20) |
| P2_9 | alt4 SSIWS0 | audio word select (96 kHz), shared; edges counted at audio start | ? (C21) |
| P2_10 | alt4 SSIRxD0 | SSIF0 RX data | ? (B22) |
| P2_11 | alt4 SSITxD0 | SSIF0 TX data (DR_MOD) | ? (E19) |
| P2_12 | alt2 RSPCK0 | DV DSP SPI clock | ? |
| P2_13 | alt2 SSL00 | DV DSP SPI select | ? (A20) |
| P2_14 | alt2 MOSI0 | DV DSP SPI data out | DSP_SO (C18) |
| P2_15 | alt2 MISO0 | DV DSP SPI data in | DSP_SI (B19) |
| P3_0 | alt3 IRQ2 | [REMOTE] CI-V busy, falling edge; also read as a port | CBSY (AB6) |
| P3_1 | alt4 TxD2 | [REMOTE] CI-V TX | CTXD (svc block) |
| P3_2 | alt4 RxD2 | [REMOTE] CI-V RX; also read as a raw level by 0x2006ad90 | CRXD (Y7) |
| P3_3 | alt2 ET_MDIO | PHY MDIO | LAN_MDIO (AA6) |
| P3_4 | alt2 ET_RXCLK |  | LAN_RXCLK (Y5) |
| P3_5 | alt2 ET_RXER |  | LAN_RXER (AA4) |
| P3_6 | alt2 ET_RXDV |  | ? |
| P3_7 | alt7 CS1 | FPGA chip select | RZ_CS1 (Y4) |
| P3_8 | alt1 LCD0_DATA0..15 | LCD RGB data (P3_8-P4_7) | LCD_B3 (V19) |
| P4_8 | IRQ0 (alt 8, not muxed by found code) | USB (A) CI-V busy; PPR4 bit 8 sampled | UDBSY |
| P4_9 | in (port) | see SCIF0 note | UDTXD1 (K21) |
| P4_10 | in (port) | see SCIF0 note | ? |
| P4_11 | alt8 IRQ3 | power-detect: reset wait, power-fail reset, standby gate | PDV (H19) |
| P4_12 | alt7 TxD1 | USB (B) serial TX | UDTXD2 (H22) |
| P4_13 | alt7 RxD1 | USB (B) serial RX | UDRXD2 (G21) |
| P4_14 | alt6 SSIRxD3 | SSIF3 RX data (DX_IF) | DX_IF (G19) |
| P4_15 | alt6 SSITxD3 | SSIF3 TX data (DR_PLY?) | ? |
| P5_0 | alt5 TxD4 | front unit TX | LTXD (block diagram) |
| P5_1 | alt5 RxD4 | front unit RX | LRXD (B11) |
| P5_2 | alt5 SCK3 | sub CPU clock (main is master) | SCSCK (A10) |
| P5_3 | out (port) | sub CPU "send now" (TxD3 pin as GPIO) | SCTXD (B10) |
| P5_4 | alt5 RxD3 | sub CPU RX; low = reply waiting | ? |
| P5_5 | out | request to the sub CPU | SCTRG (C10) |
| P5_6 | out | front-unit reset (0 = reset) | FRES (A9) |
| P5_8 | alt6 CS2 | CPLD chip select | RZ_CS2 (B8) |
| P5_9 | alt2 ET_MDC | PHY MDC | ? |
| P6_0 | alt1 D0..D15 | external data bus (P6_0-P6_15) | ? (B3) |
| P7_1 | alt1 CS3 | SDRAM select | ? (H2) |
| P7_2 | alt1 RAS | SDRAM | RZ_RAS (H1) |
| P7_3 | alt1 CAS | SDRAM | RZ_CAS (J3) |
| P7_4 | alt1 CKE | SDRAM | RZ_CKE (J2) |
| P7_5 | alt1 RD/WR | bus | RZ_RD/WR (J1) |
| P7_6 | alt1 WE0/DQMLL | bus | RZ_WE0 (K3) |
| P7_7 | alt1 WE1/DQMLU | bus | RZ_WE1 (K2) |
| P7_8 | alt1 RD | bus | RZ_RD (K4) |
| P7_9 | alt1 A1..A14 | address bus (P7_9-P8_6) | ? (K1) |
| P8_7 | alt5 ET_COL |  | ? |
| P8_8 | alt6 PWM1A | LCD backlight PWM [I] | STBDV (V2) |
| P8_10 | out | CPLD sleep (0 in standby) | CPLD_SLP (W2) |
| P8_11 | alt5 RxD5 | DATA jack RX | DRXD (W3) |
| P8_12 | out | = NOT VBUS (IRQ6 handler); 1 at power-on, 0 at power-off | ? |
| P8_13 | alt5 TxD5 | DATA jack TX | DTXD (V4) |
| P8_14 | alt8 SSIDATA4 | SSIF4 data (DX_MIC) | DX_MIC (Y2) |
| P9_0 | out | LAN PHY reset | LAN_RSTL (AB2) |
| P9_1 | out | set before SD use (SD power?) [U] | ? |
| P10_0 | ET_* (alt per manual) | MII TX/RX pins P10_0-P10_11 | LAN_TXCLK (AB4) |
| P10_12 | out via PSR10 (DMA) | port-10 bus clock | MCK (E21) |
| P10_13 | out via PSR10 (DMA) | port-10 bus data | ? |
| P10_14 | alt2 SSIRxD1 | SSIF1 RX data (DX_REC: MAIN/SUB AF) | DX_REC (D22) |
| P10_15 | out via PSR10 (DMA) | port-10 bus strobe/latch | RZ_STB (D21) |
| P11_0 | alt4 SCK6 | clock-sync serial (SCIF6) [peer U] | ? (A4) |
| P11_1 | alt4 TxD6 |  | ? (C6) |
| P11_2 | alt4 RxD6 | also read as a port by 0x2022e474 | ? (B4) |
| P11_3 | out | driven low by civ_remote_send_byte [I: [REMOTE] TX enable] | ? (C5) |
| P11_4 | in | read with P11_5 by 0x2000e428; SD card detect? [U] | ? (L4) |
| P11_9 | alt3 SCK5 | clock-sync SCIF5 (second use) | ? (T2) |
| P11_10 | alt3 TxD5 |  | ? (T3) |
| P11_12 | alt5 LCD0_TCON2 | LCD timing | ? (G2) |
| P11_13 | alt5 LCD0_TCON1 |  | ? (G1) |
| P11_14 | alt5 LCD0_TCON0 |  | ? (H3) |
| P11_15 | alt5 LCD0_CLK | LCD clock | ? (J4) |

Board-level default writers [C]:

- `board_gpio_defaults_off` 0x201002cc / `board_gpio_defaults_standby` 0x20100954 write whole
  P/PM/PMC/PIBC/PBDC/PIPC registers for ports 0-4: everything in port mode, PIPC1 = 0xff00, P2
  = 0x2020, PM2 = 0xff73, P1_5/P1_6/P4_10/P4_11/P3_2 input buffers on.
- `board_gpio_power_on` 0x20100608: P2 = 0x7024, PIBC2 = 0x8742, PIBC0 = 0x30 (P0_4, P0_5 inputs),
  P8_10 CPLD_SLP = 1.
- `system_power_off_outputs` 0x2006bdf0: P8_12 = 0, P5_6 FRES = 0, CPLD +2 bit 4, P2_2 PWRS = 0,
  P8_10 CPLD_SLP = 0.

## 10. ADC, PWM and power

**ADC** (`adc_init` 0x200fb994) [C]: module stop MSTP31 and MSTP67 cleared; P1_9, P1_10, P1_11,
P1_12 and P1_14 in alternative 1 (AN1-AN4, AN6); ADCSR = 0x20bf (ADST, CKS = 2, MDS = 111:
continuous scan AN0-AN7). `adc_read_pa_sensors` 0x201018bc copies into a status block based at
0x20479edc (0x204799dc + 0x500); the "+0x5a..+0x62" offsets below are from 0x20479edc, so the five
values occupy 0x20479f36..0x20479f3f:

| Channel | Pin | Net (svc, I) | Kept as | When |
|---|---|---|---|---|
| AN1 (ADDRB) | P1_9 | VDL_ (PA drain voltage) | 10-bit (>>6), +0x62 | always |
| AN2 (ADDRC) | P1_10 | IDL_ (PA drain current) | 12-bit (>>4), +0x60 | always |
| AN3 (ADDRD) | P1_11 | FORL_ (forward power) | 10-bit, +0x5a | only while 0x20410a2a bit 5 (TX) |
| AN4 (ADDRE) | P1_12 | REFL_ (reflected power) | 10-bit, +0x5c | TX only |
| AN6 (ADDRG) | P1_14 | ALCL_ (ALC level) | 10-bit, +0x5e | TX only |
| AN0, AN5, AN7 | P1_8 DREQ0, P1_13 WAIT, P1_15 | - | not used as analogue | - |

These feed the Vd/Id/Po/SWR/ALC meters (cross-ref: radio core).

**PWM** (`pwm1_backlight_init` 0x2005579c) [C for the registers]: STBCR3.MSTP30 cleared;
P8_8 = PWM1A (alt 6); PWCR_1 = 4; PWPR_1 = 0; PWCYR_1 = 0x3ff (a 1024-step cycle); duty in
PWBFR_1A. 0x200558dc and 0x2000e0dc update the duty. Callers are the dimmer and power paths, so
this is the LCD backlight on net STBDV [I].

**Standby and power** (`system_standby` 0x20068aac; gates 4-5) [C]: P8_10 CPLD_SLP = 0; wake
IRQs armed low-level (IRQ0, IRQ2, IRQ3, IRQ5, IRQ6; IRQ4 off); PL310 POWER_CTRL written
(standby mode / dynamic clock gating); WDT set as the standby-exit timer; STBCR1 = 0x80 (software
standby, not deep standby); `wfi` at 0x20068c18. On wake STBCR1 and PL310 are restored.
`system_power_down_clocks` (0x20068f54) changes FRQCR CKOEN (|=0x3000, then 0x1000): CKIO output
control around power-off [I]. `board_wait_power_detect` runs before anything else: the radio does
not start its RTOS until PDV (P4_11) is high or 0.7 s has passed.

## 11. v14 and other releases

- **v14 (SQ6EMM)**: no change to the vector table, `irq_handler`, the GIC library, the IRQ table
  (all 73 registrations identical: same IDs, handlers and priorities) or any driver init. Of the
  97 changed regions in the common part of the image, the only ones inside functions that touch
  peripherals are hook `bl`s in non-driver code (0x2006a0ac, 0x2006a198, 0x2006a228, 0x2006b254,
  0x200b8e70, 0x200b8f5c; 0x2000fa58 the CI-V dispatcher). The added code (0x202f6ab8-0x202f84eb,
  0x2030beb8.., 0x2040a334..) contains no peripheral address as a literal, `movw/movt` pair or raw
  word, so ICAP reaches hardware only through Icom's own drivers. [C, static scan]
- **31 official releases** (1.02-J .. 1.50-E): `irq_register_handler` moves from 0x200e4b1c (1.02)
  to 0x20106e40 (1.50), but the registered ID set is identical in all of them. The emulator's
  interrupt wiring is therefore valid for every release. [C]

## 12. Cross-references (other studies)

See the summary's cross_refs. Main ones: CI-V protocol and mailboxes (SCIF0/1/2/5 handlers),
front-panel register file (SCIF4), sub-CPU and DV-DSP protocols (SCIF3, RSPI0), audio stream
semantics (SSIF), FPGA register map and port-10 command semantics (CS1, CS2 +0xe, waveform
contents), scope (DMA ch0/1), LAN (ETHER), storage and update (SDHI, SPIBSC0/1), display (VDC5,
OpenVG, PWM backlight), RTOS (RTX SVC/SGI/tick), power state machine (0x2041039a).

## 13. Functions identified

All 459 functions, sorted by address (455 from the study plus 4 added by the verifier). Names are snake_case by subsystem. 53 entries named
`<blocks>_access_<addr>` were found only by the MMIO scanner and not read further [U].
Function starts come from `bl` targets, prologues and tail-call targets. A few entries such as
0x20105be8 also cover a small neighbouring helper (the boundaries are not perfect).

| Address | Name | Role | Tag |
|---|---|---|---|
| `0x20005060` | reset_handler | Reset vector: SCTLR I/C/Z off, mode stacks from 0x207f1740, then bus_init, mmu_build_tables, board_wait_power_detect, gic_enable, rtos start | C |
| `0x200050e0` | exc_undef_handler | Undefined-instruction vector: saves state, calls c_undef_handler (VFP lazy enable), returns past the instruction | C |
| `0x20005154` | exc_prefetch_abort_handler | Prefetch-abort vector: reads IFSR/IFAR, calls c_pabt_handler (spins on any real fault) | C |
| `0x2000518c` | exc_data_abort_handler | Data-abort vector: reads DFSR/DFAR, calls c_dabt_handler (spins on any real fault) | C |
| `0x200051c8` | exc_reserved_loop | Reserved vector 0x14: branch-to-self | C |
| `0x200051cc` | irq_handler | IRQ vector: nest count 0x20411888++, dummy HPPIR read, IAR, ID-0 errata workaround (ISACTIVER0/IPRIORITYR0 rewrite), dispatch IRQTable[id] with IRQs re-enabled (nesting), EOIR | C |
| `0x2000528c` | exc_fiq_loop | FIQ vector: branch-to-self (FIQ unused) | C |
| `0x20005500` | vfp_enable | Enables CP10/CP11 access and FPEXC.EN (called from undef handler) | I |
| `0x200056b4` | exc_svc_handler | SVC vector: RTX supervisor-call dispatcher (svc 0 = call function in ip), then RTX context-switch tail at 0x20005728 | I |
| `0x20005954` | rtx_sgi0_switch_handler | IRQ table entry 0 (SGI0): RTX deferred context switch (PendSV equivalent): calls 0x202e6e14, EOI via GICC pointer 0x20313800, then 0x202e66e4 and the switch tail | I |
| `0x200059b8` | rtx_os_tick_handler | IRQ 134 (OSTM0TINT): RTX system tick (1 ms): EOI, os_tick_irqack, rt_systick 0x202e6b98, switch tail | I |
| `0x20005ae4` | ostm1_init_freerun | STBCR5.MSTP50=0 (OSTM1 clock on), stop, CTL=2 (free-running compare) | C |
| `0x20005b10` | ostm1_stop_clock_off | Stop OSTM1, STBCR5.MSTP50=1 | C |
| `0x20005b30` | ostm1_start | OSTM1 TS=1 | C |
| `0x20005b40` | ostm1_elapsed_us | 1 if OSTM1 CNT >= us*32e6/1e6 (doubles at 0x20005d4c/0x20005d54) | C |
| `0x20005b80` | ostm1_stop | OSTM1 TT=1 | C |
| `0x20005b90` | delay_us | Busy-wait on OSTM1: start, spin until elapsed, stop | C |
| `0x20005bb4` | mtu2_module_enable | STBCR3.MSTP33=0 (MTU2 clock on) | C |
| `0x20005bc8` | mtu2_stop_all | Disables GIC 146,147,150,154,156,157,161; TSTR CST0/1/3/4=0; TIER_0/1/3/4=0 | C |
| `0x20005c74` | mtu2_tgi3a_tick_isr | GIC 154, 250 us system tick: clear TGFA_3, 0x200ec5d0; every 2nd tick 0x200ec728 + 0x201050e8 (CPLD poll); LAN 0x201fcd60 if enabled; SSIF pumps when 0x204107c0; every 10th tick 0x20200c84; 0x200d40e8; TGRA_3 += 8000 | C |
| `0x20005d80` | mtu2_tick_init | MTU2 ch3: TCR/TMDR/TIOR=0 (P0/1, normal), TCNT=0, TGRA_3=8000, TIER_3.TGIEA, register GIC 154 prio 0x18, start CST3; clears audio-run flag | C |
| `0x20005e28` | mtu2_ch0_timeout_init | MTU2 ch0: TCR_0=2 (P0/16 = 2 MHz, 0.5 us/count), free-running; TGRA..F = TCNT+1; start CST0; clears the six owner flags 0x20410000..5 | C |
| `0x20005ed4` | mtu2_ch0_arm_a | TGRA_0 = TCNT_0 + n, clear TSR_0.TGFA, owner flag 0x20410000=1 (IRQs masked) | C |
| `0x20005f24` | mtu2_ch0_release_a | Owner flag A = 0 | C |
| `0x20005f34` | mtu2_ch0_arm_b | As arm_a for TGRB_0/TGFB | C |
| `0x20005f84` | mtu2_ch0_release_b | Owner flag B = 0 | C |
| `0x20005f94` | mtu2_ch0_arm_c | TGRC_0/TGFC | C |
| `0x20005fe4` | mtu2_ch0_release_c | Owner flag C = 0 | C |
| `0x20005ff4` | mtu2_ch0_arm_d | TGRD_0/TGFD | C |
| `0x20006044` | mtu2_ch0_release_d | Owner flag D = 0 | C |
| `0x20006054` | mtu2_ch0_arm_e | TGRE_0/TSR2_0.TGFE | C |
| `0x200060a4` | mtu2_ch0_release_e | Owner flag E = 0 | C |
| `0x200060b4` | mtu2_ch0_arm_f | TGRF_0/TSR2_0.TGFF (CPLD key-write spacing, front-panel note) | C |
| `0x20006104` | mtu2_ch0_release_f | Owner flag F = 0 | C |
| `0x20006114` | mtu2_ch4_init | MTU2 ch4: P0/1 free-running, TIER_4.TGIEC, start CST4 (TGRA_4 used by the sub-CPU link, TGRC_4 by the FPGA job queue) | C |
| `0x2000e0dc` | pwm1_set_duty2 | Writes PWBFR_1A | I |
| `0x2000e428` | p11_4_5_read | PPR11 bits 4 and 5 | U |
| `0x2001db68` | data_scif5_civ_open | SCIF5 open for the CI-V-on-DATA mode: SCSPTR, IRQs off, registers GIC 241-243 -> 0x20030968, 244 -> 0x20030860 (prio 0x10) | I |
| `0x2001dc78` | data_scif5_civ_enable | SCSCR /= 0x78 (TE/RE/RIE/REIE), GIC 241-243 on | I |
| `0x2001dcc4` | data_scif5_civ_disable | SCSCR write, GIC off | I |
| `0x2001e03c` | data_scif5_send_start | First byte + TIE | I |
| `0x2001e970` | data_scif5_tie_off | SCSCR.TIE=0 | I |
| `0x2001ea20` | data_scif5_tie_off2 | SCSCR.TIE=0 | I |
| `0x2001eadc` | data_scif5_reset | SCFCR=0x30 then 6, clear errors, SCSCR | I |
| `0x2001eb88` | civ_remote_scif2_txi_isr | GIC 232: next byte via 0x2002430c when a frame is pending (0x204185f8+0x94) | C |
| `0x2001eee0` | civ_remote_scif2_read_fifo | Drains SCFRDR2 by SCFDR count | C |
| `0x2001efa4` | civ_remote_scif2_rxi_isr | GIC 229/230/231: read FIFO, collision/echo check, frame assembly (0x200242ec) | C |
| `0x2001efd0` | civ_remote_scif2_open | SCSCR=0, SCFCR=6 (FIFO reset), clear errors; registers GIC 229-231 and 232 (prio 0x18), 34 IRQ2 (0x18), 157 TGI3D (prio 8) | C |
| `0x2001f1e0` | civ_remote_scif2_init | STBCR4.MSTP45=0, P3_1 TxD2/P3_2 RxD2 (alt 4), P3_0 -> IRQ2 (alt 3), ICR1 IRQ2, TIER_3.TGIED, scif_set_baud | C |
| `0x2001f454` | civ_remote_scif2_rx_off | SCSCR write | I |
| `0x2001fb14` | civ_remote_irq2_clear | IRQRR.2=0, reads TCNT_3 | C |
| `0x2001fbb4` | civ_remote_bus_busy | P3_0 (CBSY) level and IRQRR.2 latch | C |
| `0x2001ff1c` | civ_remote_send_byte | P11_3 driven low (TX enable?), SCFTDR2 byte | I |
| `0x2001ff60` | gpio_scif0_access_2001ff60 | touches GPIO x4, SCIF0 x1 (not analysed further) | U |
| `0x20020130` | civ_usb_scif0_open | SCFCR=0x30/6, clear errors, SCSCR | C |
| `0x200201dc` | civ_usb_send_start | First byte + TIE | I |
| `0x2002022c` | civ_usb_tie_off2 | SCSCR0.TIE=0 | I |
| `0x200203ac` | civ_usb_tie_off | SCSCR0.TIE=0 | I |
| `0x20020500` | civ_usb_scif0_txi_isr | GIC 224 | C |
| `0x20020544` | civ_usb_rx_byte | Per-byte CI-V frame state machine for source 3, reads P4_8 | I |
| `0x200207e0` | civ_usb_scif0_read_fifo | Drains SCFRDR0 | C |
| `0x200208a4` | civ_usb_scif0_rxi_isr | GIC 221/222/223 | C |
| `0x200209bc` | civ_usb_scif0_init | STBCR4.MSTP47=0, ICR1 IRQ0 sense, TIER_3.TGIEC, SCSPTR; registers GIC 221-224 (prio 8), 32 IRQ0 and 156 TGI3C (prio 0) | C |
| `0x20020c4c` | civ_usb_scif0_close | SCSCR0 write, GIC 221-224/32/156 off | I |
| `0x20021608` | civ_usb_irq0_clear | IRQRR.0 = 0 | C |
| `0x20021664` | civ_usb_bus_busy | P4_8 and IRQRR.0 | C |
| `0x20021894` | civ_usb_irq0_check | IRQRR.0 / ICR0 read | I |
| `0x20021a98` | civ_usb_tx_end_wait | SCFSR0.TEND | I |
| `0x20021cd4` | civ_usb_tx_end_wait2 | SCFSR0.TEND | I |
| `0x20021e08` | civ_usb_udbsy_tgi3c_isr | GIC 156: sample P4_8 (PPR4 bit 8), re-arm TGRC_3 | C |
| `0x20021e88` | civ_usb_udbsy_irq0_isr | GIC 32 (P4_8 UDBSY edge): TGRC_3 = TCNT_3+0x260 (19 us), enable TGI3C, disable IRQ0 | C |
| `0x20021fb8` | civ_usb_tx_stop | SCSCR0.TIE=0, GIC 32/156 handling | I |
| `0x20022810` | civ_tx_end_wait_any | SCFSR.TEND of SCIF0 or SCIF2 | I |
| `0x20023184` | civ_tx_end_wait_any2 | SCFSR.TEND of SCIF0 or SCIF2 | I |
| `0x20023714` | civ_tx_start_any | Starts TX on SCIF0 or SCIF2 | I |
| `0x20023804` | scif0_access_20023804 | touches SCIF0 x6 (not analysed further) | U |
| `0x2002430c` | civ_remote_tx_next | TX path: SCFTDR2, TIE control | I |
| `0x20024384` | civ_usb_tx_next | Next TX byte, TIE off at end | I |
| `0x2003081c` | serial_function_mode | Serial function of the DATA/USB(B) ports: settings byte 0x204811ab+0xa5, forced to 5 in some DV states | I |
| `0x20030860` | data_scif5_txi_isr | GIC 244: by mode: 5 -> 0x2021dfac, 4 -> 0x2001eabc, else 0x202127bc | C |
| `0x200308a0` | data_scif5_read_fifo | Drains SCFRDR5 | C |
| `0x20030968` | data_scif5_rxi_isr | GIC 241-243: by serial_function_mode: 2 -> 0x2021df54, 4 -> 0x2001df3c, else 0x202145e0 | C |
| `0x200309c0` | data_scif5_open | SCFCR=0x36, SCEMR, SCSCR TE/RE/RIE; registers GIC 241-243 -> 0x20030968, 244 -> 0x20030860 (prio 0x10) | C |
| `0x20030abc` | scif5_access_20030abc | touches SCIF5 x4 (not analysed further) | U |
| `0x20030c18` | data_scif5_pins | STBCR4.MSTP42=0, P8_11 RxD5/P8_13 TxD5 (alt 5) = DRXD/DTXD (DATA jack) | C |
| `0x20030cc0` | serial_b_scif1_read_fifo | Drains SCFRDR1 | C |
| `0x20030d88` | serial_b_scif1_rxi_isr | GIC 225-227: read FIFO, dispatch to 0x202145e0 (port 1) | C |
| `0x20030da8` | serial_b_scif1_open | SCFCR=0x36, SCEMR, SCSCR TE/RE/RIE; registers GIC 225-227 -> 0x20030d88 and 228 -> 0x20212728 (prio 0x10) | C |
| `0x20030fb8` | serial_b_scif1_pins | STBCR4.MSTP46=0, P4_12 TxD1/P4_13 RxD1 (alt 7) = UDTXD2/UDRXD2 (second CP2102N port) | C |
| `0x20031060` | serial_b_scif1_clock_off | STBCR4.MSTP46=1 | C |
| `0x20031084` | cpg_access_20031084 | touches CPG x2 (not analysed further) | U |
| `0x20031098` | data_scif5_clock_off | STBCR4.MSTP42=1 | C |
| `0x200310bc` | data_scif5_put_poll | Polled TX (TDFE) | I |
| `0x20031114` | serial_b_scif1_put_poll | Polled TX (TDFE) | I |
| `0x2004f0dc` | riic0_start_transfer | Issues START, ICIER, first byte | I |
| `0x2004f12c` | riic0_sti_isr | GIC 193 (start condition): send address byte (0xa0/A16..17<<1/R/W) | C |
| `0x2004f1a0` | riic0_spi_isr | GIC 192 (stop condition): finish/restart state machine at 0x204270dc | C |
| `0x2004f1f4` | riic0_txi_isr | GIC 191 (TXI): send word address high/low then data bytes | C |
| `0x2004f2c0` | riic0_tei_isr | GIC 189 (TEI): issue restart (read) or stop | C |
| `0x2004f330` | riic0_rxi_isr | GIC 190 (RXI): read ICDRR into buffer, ACKBT/WAIT handling near the end | C |
| `0x2004f3e4` | riic0_naki_isr | GIC 194 (NACK): stop and retry (EEPROM busy) | C |
| `0x2004f454` | riic0_wait_bus_free | Polls ICCR2.BBSY with delay_us(1) | C |
| `0x2004f4e8` | riic0_transfer | Blocking wrapper | I |
| `0x2004f598` | eeprom_bb_scl_high | Bit-bang: P1_0 SCL high (PSR1) | I |
| `0x2004f670` | eeprom_bb_sda_out | Bit-bang: P1_1 output | I |
| `0x2004f704` | eeprom_bb_sda_dir | Bit-bang: P1_1 direction | I |
| `0x2004f7a8` | eeprom_bb_start | Bit-bang START | I |
| `0x2004f864` | riic0_stop | ICIER=0, STBCR9.MSTP97=1 | C |
| `0x2004f8cc` | riic0_init | STBCR9.MSTP97=0, ICCR1 reset (0x4c->0xcc), SARL0=0xa0, ICMR1=0x10, ICBRL=0xf7 ICBRH=0xf2 (~370 kHz), ICMR3=0x10, ICFER=0x32; registers GIC 189-194 prio 0x18 | C |
| `0x2004fc38` | eeprom_logical_to_phys | Settings address interleave (bring-up gate 22) | C |
| `0x2004fc54` | eeprom_bb_pins_to_riic | P1_0/P1_1 back to RIIC0 function | I |
| `0x2004fcc0` | eeprom_bb_scl_pulse | Bit-bang clock | I |
| `0x200503e0` | eeprom_bb_sda_low | PMSR1: P1_1 driven low | I |
| `0x200509dc` | eeprom_bb_sda_release | PMSR1: P1_1 released (input) | I |
| `0x20050fa4` | eeprom_bb_read_bytes | Bit-bang byte read, samples P1_1 (PPR1 bit 1) | C |
| `0x200513c4` | gpio_access_200513c4 | touches GPIO x2 (not analysed further) | U |
| `0x20051c68` | eeprom_bb_init | P1_0/1 to port mode, PIBC1 bit 1 on | I |
| `0x2005579c` | pwm1_backlight_init | STBCR3.MSTP30=0, P8_8 -> PWM1A (alt 6), PWCR_1=4, PWPR_1=0, PWCYR_1=0x3ff, PWBFR_1A=0, +6=0xfe, start | I |
| `0x20055860` | pwm1_stop | STBCR3.MSTP30=1 | C |
| `0x200558dc` | pwm1_set_duty | Writes PWBFR_1A (duty) | I |
| `0x2005b5e8` | spibsc0_set_read_mode | DRCMR (cmd 0xeb quad read), DRENR, DRDRENR, DREAR | C |
| `0x2005b69c` | spibsc0_read_status | SMCMR read status (0x05), SMRDR0 | C |
| `0x2005b714` | spibsc0_read_status2 | SMCMR read status/config, SMRDR0 | C |
| `0x2005b7b8` | spibsc0_wait_ready | CMNSR poll | I |
| `0x2005b91c` | spibsc0_erase_sector | SMCMR=0x06 (WREN) then 0xd8 (64 KiB erase), SMADR, CMNSR.TEND poll | C |
| `0x2005b9ac` | spibsc0_init_xip | SPIBSC0 CMNCR=0x81fff320, DRCR read-cache flush, DREAR | C |
| `0x2005bdc4` | spibsc1_p2_4_toggle | P2_4 as GPIO output toggled (manual clocking) | U |
| `0x2005be40` | spibsc1_init | STBCR9.MSTP92=0, P2_0 SPBIO00_1/P2_1 SPBIO10_1 (alt 4), P2_4 SPBCLK_1/P2_5 SPBSSL_1 (alt 5), CMNCR=0x81fff368, SSLDR, SPBCR | C |
| `0x2005bf54` | cpld_cfg_bits_clear | CPLD +2 bit 0 and +0xc bit 7 cleared | I |
| `0x2005bf80` | spibsc1_cmd | SMCMR, SMCR=1 | I |
| `0x2005bfc0` | spibsc1_read_status | SMRDR0 | I |
| `0x2005c03c` | spibsc1_read_status2 | SMRDR0 | I |
| `0x2005c0b8` | spibsc1_access_2005c0b8 | touches SPIBSC1 x1 (not analysed further) | U |
| `0x2005c1f0` | spibsc1_program | SMWDR0 write | I |
| `0x2005c26c` | spibsc1_erase_sector | 0xd8 erase | I |
| `0x2005c2fc` | spibsc1_wait_ready | CMNSR | I |
| `0x2005c82c` | front_upd_send_byte | Front-CPU updater polled TX | I |
| `0x2005c898` | front_upd_recv_byte | Front-CPU updater polled RX | I |
| `0x2005cc58` | front_upd_irqs_off | Disables GIC 237-240 for the polled updater | C |
| `0x2005d658` | front_reset_assert | PSR5: P5_6 FRES=0 | C |
| `0x2005d7e8` | subcpu_upd_p53_gpio | Updater copy of subcpu_p53_gpio | I |
| `0x2005d918` | subcpu_upd_send_byte | Updater: SCSCR=0x20, SCFTDR3 byte, waits P0_5 | I |
| `0x2005dab0` | subcpu_upd_recv_byte | Updater: reads SCFRDR3, PPR5 bit 4 | I |
| `0x2005dca4` | subcpu_upd_irqs_off | Disables GIC 233-236, 56, 159 for the polled updater | C |
| `0x2005f7b4` | spibsc0_program_page | SMCMR 0x01/0x06/0x02, SMWDR0 data | C |
| `0x20068364` | boot_slot_select | Compares the slot marker at 0x18ff0000 and picks slot A (0x18010000) or B (0x18800000) for a copy to 0x0c000000 | I |
| `0x200683c0` | cpg_ostm0_access_200683c0 | touches OSTM0 x2, CPG x2 (not analysed further) | U |
| `0x200683f0` | cpg_ostm0_access_200683f0 | touches CPG x2, OSTM0 x2 (not analysed further) | U |
| `0x20068420` | wdt_reset_protect_ram | IRQs off, SYSCR2=0xef (write-protect large-RAM page 4, 0x20800000-0x209fffff), WRCSR=0x5a5f (reset on overflow), WTCNT=0xfe, WTCSR watchdog mode CKS=7 start; spins until reset | C |
| `0x20068478` | wdt_reset_now | As above without the SYSCR2 write: immediate watchdog reset | C |
| `0x200684c4` | irq3_pdv_wake_isr | GIC 35: disable IRQ3, clear IRQRR.3 (standby wake on power-detect) | C |
| `0x200684e8` | irq3_pdv_fail_isr | GIC 35: disable, clear IRQRR.3, then wdt_reset_now: power-detect low while running = immediate watchdog reset | C |
| `0x20068508` | irq3_pdv_arm | P4_11 -> IRQ3 (alt 8), ICR1 IRQ3 low level when arg != 0, rising edge when arg = 0, clear IRQRR.3, register GIC 35 -> irq3_pdv_fail_isr (arg!=0) or irq3_pdv_wake_isr | C |
| `0x200686d4` | irq0_set_sense | ICR1 bits 0-1 (IRQ0 sense) | C |
| `0x2006874c` | irq2_set_sense | ICR1 bits 4-5 (IRQ2 sense) | C |
| `0x200687c4` | irq6_vbus_isr | GIC 38: disable IRQ6, clear IRQRR.6, P8_12 = !P1_6 (VBUS) unless flag 0x2041065e | C |
| `0x20068820` | irq6_vbus_arm | P1_6 -> IRQ6 (alt 4), ICR1 IRQ6 bits 12-13 = 01 (falling edge), register GIC 38 | C |
| `0x20068920` | irq5_pwrk_isr | GIC 37: power key press in standby; needs P4_11 high, P1_5 low >= 90 ms (OSTM1) | C |
| `0x200689ac` | irq5_pwrk_arm | P1_5 -> IRQ5 (alt 4), ICR1 IRQ5 bits 10-11 = 01 (falling edge), register GIC 37 prio 0x10 | C |
| `0x20068aac` | system_standby | Power-off standby: P8_10 CPLD_SLP=0, wake IRQs armed, PL310 POWER_CTRL, WDT as standby-exit timer (WTCSR 0xa518/0xa51e, WTCNT 0x5ab1), STBCR1=0x80, wfi; on wake restores and continues | C |
| `0x20068dbc` | power_detect_clear | Clears IRQRR.4/related, CPLD +2 bit 4 set | I |
| `0x20068f54` | system_power_down_clocks | Power-off path: IRQRR, CPLD +2 bit 4, FRQCR CKOEN changes (0x3000 then 0x1000) | I |
| `0x2006a0c8` | p9_1_set | PSR9: P9_1=1 (SD-card power or similar, set before SDHI use) | U |
| `0x2006a20c` | gpio_access_2006a20c | touches GPIO x2 (not analysed further) | U |
| `0x2006ab88` | sdhi0_access_2006ab88 | touches SDHI0 x1 (not analysed further) | U |
| `0x2006ad90` | crxd_level_read | PPR3 bit 2 (P3_2 = CRXD) as a raw level: service/adjust strap check like the IC-7300 P6_10 one | I |
| `0x2006ae0c` | gpio_access_2006ae0c | touches GPIO x2 (not analysed further) | U |
| `0x2006ae64` | gpio_access_2006ae64 | touches GPIO x2 (not analysed further) | U |
| `0x2006b068` | system_power_on_sequence | Power-on bring-up: IRQ3 arm, board_gpio_power_on, CPLD init, sub-CPU link init, FPGA config, port-10 bus, DV DSP link, scope DMA, ... | I |
| `0x2006b70c` | system_early_init | Reads WRCSR (watchdog-reset cause), P4_11, GPIO defaults (board_gpio_defaults_off), CPLD defaults, LAN reset, ETHER pins, RIIC0/RIIC1 init | I |
| `0x2006bdf0` | system_power_off_outputs | P8_12=0, P5_6 FRES=0, CPLD +2 bit 4 set, P2_2 PWRS=0, P8_10 CPLD_SLP=0; waits MTU2 ch0 TGFB | C |
| `0x2006c03c` | pdv_read | Reads P4_11 (PDV) | C |
| `0x2006c334` | irq3_clear_flag | Clears IRQRR.3 | C |
| `0x2006c430` | board_wait_power_detect | At reset: P4_11 input buffer on, OSTM1 free-run, wait until P4_11 (PDV) high or 0x155cc00 counts (0.7 s), restore | C |
| `0x2006c4e8` | dmaint0_fpga_bulk_isr | GIC 41: CHCTRL0 CLRTC, start ch6 (SETEN/STG) | C |
| `0x2006c508` | dmaint6_fpga_copy_isr | GIC 47: CHCTRL6 CLRTC, start ch10 (port-10 waveform), CS1+4 = 0x55 (ack to FPGA) | C |
| `0x2006c538` | fpga_bulk_dma_init | P1_8 -> DREQ0 (alt 4); ch0: CS1 0x04000000 (fixed, 128-bit) -> 0x204671e0, 40000 B, DREQ0 rising edge, block; ch6: 0x204671e0 -> SDRAM 0x0c2d99c0 40000 B (mem-mem); DMAINT0/6 handlers; CS1+8=0x5501 | C |
| `0x2006c6cc` | fpga_bulk_dma_stop | CLREN on ch0 and ch6, waits until both idle | C |
| `0x20079de8` | pwrk_read | PPR1 bit 5 (P1_5 PWRK) | C |
| `0x2007b684` | front_scif4_rxi_isr | GIC 237/238/239: drains FIFO (SCFDR), clears DR/ER/BRK/ORER, FE..FD frames into register file 0x2047a01c | C |
| `0x2007b84c` | front_scif4_txi_isr | GIC 240: sends next byte from 0x20470e51, FF-escapes >= 0xFD, ends with FD and TIE off | C |
| `0x2007b8fc` | front_scif4_init | STBCR4.MSTP43=0, P5_0 TxD4/P5_1 RxD4 (alt 5), async 8N1, scif_set_baud (38400), SCFCR=6 then 0, register GIC 237-240 prio 0x10 | C |
| `0x2007bbb4` | front_scif4_stop | SCSCR=0, STBCR4.MSTP43=1 | C |
| `0x2007bbfc` | front_scif4_send_start | First byte + SCSCR.TIE | C |
| `0x2007bf8c` | front_scif4_tx_done | SCFSR.TEND | C |
| `0x200b8c74` | pdv_check_1 | P4_11 test | C |
| `0x200b9048` | pdv_check_2 | P4_11 test | C |
| `0x200b93f0` | pdv_check_3 | P4_11 test | C |
| `0x200b9694` | gpio_access_200b9694 | touches GPIO x2 (not analysed further) | U |
| `0x200ca5d0` | irq4_rtc_arm | P1_4 -> IRQ4 (alt 4), ICR1 IRQ4 bits 8-9 = 01 (falling edge); not registered with the GIC (main loop polls IRQRR.4) | C |
| `0x200ca708` | irq4_rtc_disarm | ICR1 IRQ4 bits cleared, GIC 36 disabled | C |
| `0x200ca73c` | riic1_start | START + ICIER=0x14 | I |
| `0x200ca88c` | riic1_restart | Restart for read | I |
| `0x200caa74` | riic1_stop_cond | STOP | I |
| `0x200caa90` | riic1_naki_isr | GIC 202 | C |
| `0x200caad0` | riic1_sti_isr | GIC 200? (INTIICSPI1=200 / STI1=201): sends 0x64/0x65 (RTC 0x32 W/R) | I |
| `0x200cab30` | riic1_sti1_isr | GIC 201 (STI1): clears ICSR2.START, state machine 0x204830a4 | C |
| `0x200cab9c` | riic1_rxi_isr | GIC 198 (RI1): ICDRR read | C |
| `0x200cac5c` | riic1_tei_isr | GIC 197 (TEI1) | C |
| `0x200cacdc` | riic1_txi_isr | GIC 199 (TI1): ICDRT write | C |
| `0x200cad84` | riic1_init | STBCR9.MSTP96=0, P1_2 input, ICCR1 reset, ICBRL=0xf7, ICSER=8; registers GIC 197-202 prio 0x18 (RTC RX-8803 at 0x32) | C |
| `0x200cb1fc` | riic1_stop | ICIER=0, STBCR9.MSTP96=1 | C |
| `0x200cb2b4` | irq4_rtc_poll | IRQRR.4 read and clear (RTC 1 Hz /INT) | C |
| `0x200e5a3c` | ssif_pins_init | STBCR11 SSIF0/1/3/4/5 on, STBCR8 SCUX on, SCUX +0x700/+0x75c, pins P2_6 SSIRxD5, P2_8-11 SSIF0, P4_14/15 SSIF3, P8_14 SSIDATA4, P10_14 SSIRxD1 | C |
| `0x200e5d0c` | ssif_dma_init | DMA ch3/4/5/8/9/11/12 and DMARS1-6 for the SSIF streams | C |
| `0x200e6158` | ssif_start | Enables SSIFs/DMA, waits for 10 edges on P2_9 (SSIWS0) within MTU2 ch0 TGRA timeout, sets run flag 0x204107c0 | C |
| `0x200e647c` | ssif_stop_all | Stops DMA ch3/4/5/8/9/11/12, resets SSIF0/1/3/4/5 | C |
| `0x200e65f4` | audio_init_once | Runs ssif_stop_all, ssif_pins_init, ssif_dma_init, ssif_start (see audio-path.md) | C |
| `0x200e6d60` | dmac_access_200e6d60 | touches DMAC x2 (not analysed further) | U |
| `0x200e6f10` | dmac_access_200e6f10 | touches DMAC x2 (not analysed further) | U |
| `0x200e7110` | dmac_access_200e7110 | touches DMAC x2 (not analysed further) | U |
| `0x200e721c` | dmac_access_200e721c | touches DMAC x7 (not analysed further) | U |
| `0x200e73d4` | dmac_access_200e73d4 | touches DMAC x7 (not analysed further) | U |
| `0x200e74bc` | dmac_access_200e74bc | touches DMAC x7 (not analysed further) | U |
| `0x200e7584` | dmac_access_200e7584 | touches DMAC x7 (not analysed further) | U |
| `0x200ec604` | dmac_set_round_robin | DCTRL0_7 = DCTRL8_15 = 1 (round-robin channel priority) | C |
| `0x200ec61c` | timers_init | ostm1_init_freerun, dmac_set_round_robin, mtu2_tick_init, mtu2_ch0_timeout_init, mtu2_ch4_init, then flash checks | C |
| `0x200f0b94` | mtu2_ch0e_poll | Reads TSR2_0.TGFE | I |
| `0x200fb994` | adc_init | STBCR3.MSTP31 and STBCR6.MSTP67 clear, P1_9-12/P1_14 -> AN1-4/AN6, ADCSR=0x20bf (continuous scan AN0-AN7, CKS=2, start) | C |
| `0x200fba34` | adc_stop | ADCSR=0, A/D clocks off | C |
| `0x200fba90` | scif_set_baud | SCSMR/SCBRR from table 0x203135c4 (idx 0-5 = 4800..115200 at P1 64 MHz) into the channel pointers at 0x203135e8; SCIM table 0x203135dc | C |
| `0x200fbb00` | mtu2_ch1_init | MTU2 ch1 (TCR/TMDR/TIOR), TIER_1 TGIEA/TGIEB, start CST1: per-channel callback timers for GIC 146/147 | C |
| `0x200fbbf4` | mtu2_ch1_arm_callback | Arms TGRA_1 or TGRB_1 = TCNT_1 + 8000, registers fn (argument) on GIC 146 or 147 and enables it; samples CPLD +4 bit 3 | C |
| `0x200fbf3c` | mtu2_tgi1a_rearm | TGRA_1 re-arm + clear TGFA_1, reads CPLD +4 bit 2 | I |
| `0x200fbf80` | mtu2_tgi1b_rearm | TGRB_1 re-arm + clear TGFB_1, reads CPLD +4 bit 3 | I |
| `0x200fbfc4` | mtu2_tgi1a_ack | TGRA_1 += period, clear TGFA_1 | I |
| `0x200fbff4` | mtu2_tgi1b_ack | TGRB_1 += period, clear TGFB_1 | I |
| `0x200fc5f4` | mtu2_ch4c_arm | TGRC_4 = TCNT_4 + n, clear TGFC_4 (FPGA job-queue pacing) | C |
| `0x200fc62c` | fpgaq_tgi4c_isr | GIC 161: disable, clear TGFC_4, run next job from the queue at 0x204b72c0 (74 slots of 12 bytes, head +0x379, tail +0x378), re-arm | C |
| `0x200fc694` | fpgaq_timer_init | TIER_4.TGIEC=1, register GIC 161 -> fpgaq_tgi4c_isr prio 0x18 | C |
| `0x200fc814` | fpga_shadow_read_group | Bus reads 0x04000400+group*0x40+0x340.. into the FPGA shadow | C |
| `0x200fcbb0` | fpga_identity_check | Reads 0x040007ec ("Icom") and clears the FPGA-present flag 0x204b6a8a otherwise (gate 17) | C |
| `0x200fcca8` | fpga_version_format | Formats 0x040007f0 into version slot +0x10 | C |
| `0x200fcd58` | fpga_window_access | CS1 +0x400 window access | I |
| `0x200fce44` | fpga_reg738_write | CS1 +0x738 (mode/TX register, gate 23) | I |
| `0x200fce6c` | fpga_window_access2 | CS1 +0x400 window access | I |
| `0x200fd374` | fpga_reg600_73c | CS1 +0x600 / +0x73c | I |
| `0x200fd3ac` | cs1_access_200fd3ac | touches CS1_FPGA x1 (not analysed further) | U |
| `0x200fd3e4` | fpga_window_access3 | CS1 +0x400 window access | I |
| `0x200feaf4` | cpld_access_feaf4 | CPLD base use | U |
| `0x200ff298` | vbus_read | PPR1 bit 6 (P1_6 VBUS) | C |
| `0x200ff550` | gpio_access_200ff550 | touches GPIO x2 (not analysed further) | U |
| `0x200ff70c` | cpld_status4_bit0 | CPLD +4 bit 0 | U |
| `0x200ff900` | cpld_status8_bits | CPLD +8 bits 1, 2 | U |
| `0x200ffee0` | bsc_cs1_init | CS1BCR=0x14890c00 CS1WCR=0x000401c1 (FPGA window) | C |
| `0x200fff00` | bsc_cs2_cs3_sdram_init | CS2BCR=0x12490a00 CS2WCR=0x140 (CPLD), CS3BCR=0x4c00 CS3WCR=0x2492 SDCR=0x808 RTCOR=0xa55a00fa (SDRAM), AXIBUSCTL3..6 | C |
| `0x200fff20` | bsc_sys_access_200fff20 | touches BSC x8, SYS? x6 (not analysed further) | U |
| `0x200fffa4` | bus_pins_init | Reset-time: P1_13 WAIT, P3_7 CS1, P5_8 CS2, P6_0-15 D0-15, P7_1-15/P8_0-6 CS3/RAS/CAS/CKE/RD/WE/A1-A14; BSC CMNCR | C |
| `0x20100288` | bsc_sdram_read_sdcr | Reads SDCR | I |
| `0x2010029c` | bsc_sdram_refresh_kick | Reads RTCOR, writes RTCNT | I |
| `0x201002cc` | board_gpio_defaults_off | Ports 0-4: P/PM/PMC/PIBC/PBDC/PIPC defaults for the powered-down state (PIPC1=0xff00, P2=0x2020, PM2=0xff73 ...) | C |
| `0x20100608` | board_gpio_power_on | Power-on port defaults: P2=0x7024, PIBC0=0x30, PIBC2=0x8742, P8_10 CPLD_SLP=1, ... | C |
| `0x20100954` | board_gpio_defaults_standby | Same register set as board_gpio_defaults_off, used on the standby path | I |
| `0x20100c5c` | cpld_defaults_off | CPLD +0=0x10 +2=0x10 +4..+0xe=0 (power-off defaults) | C |
| `0x20100c8c` | cpld_defaults_on | Same values at power-on | C |
| `0x20100d7c` | front_reset_release | PSR5: P5_6 FRES=1 | C |
| `0x20100dfc` | cpld_fpga_cfg_prepare | CPLD +2 bit 0, +0xc bit 7, +0 bit 3; calls adc_init | I |
| `0x20100e48` | spibsc1_init_cfg | Second copy of spibsc1_init used by FPGA configuration | C |
| `0x20100f5c` | spibsc1_read_cmd | SMADR=addr (e.g. 0x100000), SMCMR, SMENR=0x4700, SMCR=0x101 | C |
| `0x20100fb8` | spibsc1_pins_release | P2_0/1/4/5 back to port mode, STBCR9.MSTP92=1 | C |
| `0x20101060` | fpga_configure | FPGA configuration state machine over CPLD +2/+8/+0xc (bring-up gate 8) | C |
| `0x201010cc` | gpio_access_201010cc | touches GPIO x4 (not analysed further) | U |
| `0x2010149c` | fpga_cfg_stream | Streams configuration chunks, CPLD +0 | I |
| `0x20101644` | cs2_access_20101644 | touches CS2_CPLD x3 (not analysed further) | U |
| `0x201018bc` | adc_read_pa_sensors | ADDRD/E/G (AN3 FORL, AN4 REFL, AN6 ALCL) >>6 when TX flag 0x20410a2a bit 5, ADDRC (AN2 IDL) >>4, ADDRB (AN1 VDL) >>6 -> status block 0x20479f36.. | C |
| `0x2010237c` | p10bus_timer_init | MTU2 ch2: TCR_2=0x20 (clear on TGRA, P0/1), TGRA_2=12 (2.46 MHz word rate), TIER_2.TGIEA (DMA request source) | C |
| `0x201023a8` | p10bus_dma_start | ch10: N0SA 0x204b7660, N0DA PSR10 (0xfcfe3128), N0TB, SWRST/SETEN; TSR_2 clear; start CST2 | C |
| `0x20102468` | p10bus_encode_bits | Per bit MSB first: PSR10 word (mask P10_12/P10_13, data on P10_13, clock low) then 0x10001000 (P10_12 high); end: clock low, P10_15 strobe high then low | C |
| `0x201024cc` | p10bus_build_frame | Builds the waveform for an 8-, 16- or 12-bit word set at 0x204b7660; returns chip index | C |
| `0x201025b4` | fpgaq_run | Runs the next queued register job: selects chip on CPLD +0xe, builds waveform, starts DMA | I |
| `0x20102660` | dmaint10_p10bus_isr | GIC 51: stop CST2, clear TGFA_2, CHCTRL10 CLREND/CLRTC/CLREN, CPLD +0xe = 0 (deselect), clear busy 0x204109ba, run next job (fpgaq_run 0x201025b4) | C |
| `0x201026b8` | p10bus_dma_init | ch10 CHCFG=0x00222162, DMARS5 low = 0x4b (TGIA_2), register DMAINT10 prio 0x18 | C |
| `0x20102870` | p10bus_select_chip1 | CPLD +0xe = 1 | C |
| `0x201028fc` | p10bus_select_chip1b | CPLD +0xe = 1 | C |
| `0x20102a18` | p10bus_send_init_tables | Plays the three init waveforms (76/140/1296 bytes) with CPLD +0xe selects | C |
| `0x20102a80` | cs2_access_20102a80 | touches CS2_CPLD x2 (not analysed further) | U |
| `0x20102acc` | p10bus_select_chip4 | CPLD +0xe = 4 | C |
| `0x20102f9c` | scope_dma_ack | CHCTRL1 /= 0x62 | I |
| `0x2010302c` | dmac_access_2010302c | touches DMAC x3 (not analysed further) | U |
| `0x20103098` | dmaint1_scope_isr | GIC 42: CHCTRL1 CLREND/CLRTC/CLREN, flag 0x20410a05=4 | C |
| `0x201030b8` | scope_dma_init | ch1: CHCFG 0x00422401 (auto request, block, src increment), N0DA 0x204b7c00, N0TB 0x1dc; register DMAINT1 | C |
| `0x20103134` | scope_unit_poll | Checks CS1 0x04000800+n*0x400+0x10 status vs expectation, points ch1 N0SA at unit+0x40, CHCTRL1 /= SETEN/STG | C |
| `0x201031f4` | scope_dma_stop | CHCTRL1 CLREN | I |
| `0x20103224` | dmac_access_20103224 | touches DMAC x2 (not analysed further) | U |
| `0x2010328c` | scope_unit_access | CS1 +0x800 scope units | I |
| `0x201035a4` | scope_unit_access2 | CS1 +0x800 scope units | I |
| `0x20104038` | subcpu_p53_gpio | P5_3 port mode output (PMC/PFC/PBDC/PM) | C |
| `0x20104168` | subcpu_tgi4a_isr | GIC 159: link turnaround/timeout: clear TGFA_4; state 1: wait SCFSR3.TEND, SCSCR=0, P5_3 then P5_5 high; state 2: SCSCR=0x50 (RE/RIE) to receive | C |
| `0x201042ec` | subcpu_send_block | P5_5 request low, waits P0_5 (SCACK), SCSCR=0xa0 (TE+TIE? clock), DMA ch15 N0TB, TGRA_4 timeout (+0x640 ...) | C |
| `0x201043b8` | dmac_mtu2_scif3_access_201043b8 | touches DMAC x5, SCIF3 x2, MTU2 x6 (not analysed further) | U |
| `0x201044fc` | subcpu_dma_ack | CHCTRL15 /= 0x62 | C |
| `0x20104528` | dmaint15_subcpu_tx_isr | GIC 56: CHCTRL15 /= 0x62 | C |
| `0x2010453c` | subcpu_receive_start | P5_3 (TxD3 as GPIO) low = send now; TGRA_4 = TCNT_4+0x640 timeout; enables TGI4A | C |
| `0x201045c8` | subcpu_scif3_rxi_isr | GIC 235: FC/FE/FF framing decode into 0x204b8020+0x62+offset | C |
| `0x201047e0` | subcpu_scif3_init | STBCR4.MSTP44=0, P5_2 SCK3/P5_4 RxD3 (alt 5), SCSMR=0x80 (clock sync), SCBRR=7 (~2 Mbit/s: clock-sync B = Pphi/(8*2^(2n-1)*(N+1)) = Pphi/32, ~2.0 Mbit/s at P1phi 64 MHz; confirmed(static) by a separate clean-room project from 63 real-radio snapshots: SCSMR 0x0080 CKS=0, SCBRR 0x07. An earlier ~2 Mbit/s 'correction' used the async Pphi/64 formula and was wrong.), ch15 CHCFG 0x0020026f N0SA 0x204b8020 N0DA SCFTDR3, DMARS7 high 0x6d, MTU2 ch4 TGRA; registers GIC 235, 56, 159 prio 0x18 | C |
| `0x20104a2c` | subcpu_scif3_stop | STBCR4.MSTP44=1 | C |
| `0x20104a58` | subcpu_version_query | Version slots +0/+8 exchange (bring-up gate 16), reads P5_4 | C |
| `0x20104d98` | subcpu_reply_waiting | PPR5 bit 4 (RxD3 held low by the sub CPU = reply waiting) | C |
| `0x201050e8` | cpld_poll_tick | From the tick (every 500 us): CPLD +0 bit 4 set, read CPLD +4 bit 1; waits on TSR2_0.TGFE | I |
| `0x201053cc` | cs2_mtu2_access_201053cc | touches CS2_CPLD x5, MTU2 x2 (not analysed further) | U |
| `0x20105440` | cpld_poll_end | CPLD +0 bit 4 clear, read CPLD +4 bit 1 | I |
| `0x201054b0` | cpld_key_write | Writes CPLD +0/+2 spaced by MTU2 ch0 TGRF (TSR2_0.TGFF poll), front-panel note | C |
| `0x20105578` | cs2_mtu2_access_20105578 | touches MTU2 x2, CS2_CPLD x9 (not analysed further) | U |
| `0x20105920` | p8_12_set | PSR8: P8_12=1 (net unknown, cleared at power-off) | I |
| `0x20105a04` | cpld_status6_bit5 | CPLD +6 bit 5 | U |
| `0x20105a9c` | vbus_read2 | Not only a read: takes NOT PPR1 bit 6 (P1_6 VBUS), passes it to 0x20105920, then calls 0x20105a04(0) and tail-calls 0x20105a04(1). Name kept; role per verifier | I |
| `0x20105ae0` | cs2_access_20105ae0 | touches CS2_CPLD x1 (not analysed further) | U |
| `0x20105bc0` | gic_enable_distributor | GICD_CTLR /= 1 | C |
| `0x20105bd4` | gic_disable_distributor | GICD_CTLR &= ~1 | C |
| `0x20105be8` | gic_distributor_info | Returns GICD_TYPER with ITLinesNumber forced to 0x12 (=608 IDs) - why the emulator needs 608 | C |
| `0x20105bfc` | gic_distributor_implementer | Returns GICD_IIDR | C |
| `0x20105c08` | gic_set_target | Byte write ITARGETSR[id] = mask&0xf | C |
| `0x20105c28` | gic_set_pending_bulk | Writes ISPENDR words from an array (unused helper) | I |
| `0x20105c68` | gic_get_target | Reads ITARGETSR[id] | C |
| `0x20105c88` | gic_enable_interface | GICC_CTLR /= 1 | C |
| `0x20105c9c` | gic_disable_interface | GICC_CTLR &= ~1 | C |
| `0x20105cb0` | gic_acknowledge_pending | Returns GICC_IAR & 0xffff | C |
| `0x20105cc0` | gic_end_interrupt | GICC_EOIR = id | C |
| `0x20105ccc` | gic_enable_irq | ISENABLER[id/32] = 1<<(id%32) | C |
| `0x20105cec` | gic_disable_irq | ICENABLER[id/32] = 1<<(id%32) | C |
| `0x20105d0c` | gic_set_pending_irq | ISPENDR bit set | C |
| `0x20105d2c` | gic_clear_pending_irq | ICPENDR bit set | C |
| `0x20105d4c` | gic_set_configuration | Read-modify-write the 2-bit ICFGR field; no callers outside init | C |
| `0x20105d94` | gic_set_priority | Byte write IPRIORITYR[id] | C |
| `0x20105db0` | gic_get_priority | Byte read IPRIORITYR[id] | C |
| `0x20105dcc` | gic_set_priority_mask | GICC_PMR = v&0xff | C |
| `0x20105ddc` | gic_set_binary_point | GICC_BPR = v&7 | C |
| `0x20105dec` | gic_get_binary_point | Reads GICC_BPR | C |
| `0x20105df8` | gic_get_irq_status | (active<<1)/pending for id | C |
| `0x20105e2c` | gic_send_sgi | GICD_SGIR = filter<<24/targets<<16/id | C |
| `0x20105e50` | gic_dist_init | Disable distributor; IDs 32..607: disable, priority = mid (read-back of 0xff >> 1), target CPU0; ICFGR1..33 from the Renesas RZ/A1H edge/level table; enable distributor. Priority write is 0x7c (held 0x78); target byte is 0xff&0xf = 0x0f | C |
| `0x20105ff4` | gic_cpu_interface_init | Disable CPU IF; IDs 0..31 disable + mid priority; enable CPU IF; BPR=3; PMR=0xff | C |
| `0x20106054` | gic_enable | gic_dist_init then gic_cpu_interface_init | C |
| `0x201066f0` | mmu_build_tables | Builds the translation table at 0x20000000 (CS1/CS2/CS3/SPIBSC windows, RAM, peripheral space) and enables the MMU | I |
| `0x20106b8c` | mmu_tt_section | Fills 1 MB section descriptors (used by mmu_build_tables) | I |
| `0x20106c10` | l2c_sync | PL310 CACHE_SYNC = 0 | C |
| `0x20106c20` | l2c_get_id | PL310 CACHE_ID | C |
| `0x20106c2c` | l2c_get_type | PL310 CACHE_TYPE | C |
| `0x20106c38` | l2c_invalidate_all | INV_WAY = all ways (8 or 16 per AUX_CTRL bit 16), wait, sync | C |
| `0x20106c80` | l2c_clean_inv_all | CLEAN_INV_WAY = all ways, wait, sync | C |
| `0x20106cc8` | l2c_enable | CTRL=0, +0x220=0, DEBUG_CTRL=0, D_LOCKDOWN0=0, SYNC=0, CTRL=1 | C |
| `0x20106cfc` | l2c_disable | CTRL=0, sync | C |
| `0x20106d0c` | l2c_inv_pa | INV_PA | C |
| `0x20106d18` | l2c_clean_pa | CLEAN_PA | C |
| `0x20106d24` | l2c_clean_inv_pa | CLEAN_INV_PA | C |
| `0x20106d4c` | cpu_halt_loop | dsb; sev; wfe; wfe; loop | C |
| `0x20106d60` | os_tick_init | OSTM0: STBCR5.MSTP51=0, stop, CTL=1 (interval, IRQ at start), CMP=0x7d00 (32000 counts = 1 ms at P0 32 MHz), start; returns IRQ 134 | C |
| `0x20106d94` | os_tick_val | Returns OSTM0 CNT | C |
| `0x20106da0` | os_tick_ovf | Returns 0 | C |
| `0x20106da8` | os_tick_irqack | No-op (OSTM interrupt needs no ack) | C |
| `0x20106dbc` | cpu_cache_init | TLB/I-cache/BTAC invalidate, D-cache invalidate (0x20005454), SCTLR I/Z/C on, then L2C id check, invalidate, enable | C |
| `0x20106e40` | irq_register_handler | IRQTable[id]=fn if id<IRQCount (0x20410a8c, = 587); returns 0/1. 73 call sites: 71 installs, 2 NULL stores from vdc5_vline_irq_teardown | C |
| `0x20106e68` | irq_unregister_handler | IRQTable[id]=0 if id<IRQCount; no callers | C |
| `0x20106e94` | gic_enable_tailcall | b gic_enable (called from reset) | C |
| `0x20106e98` | rtx_irq_setup | Registers SGI0 -> 0x20005954 and ID 134 -> 0x200059b8, then svc #1 and continues RTX start at 0x200843f4 | C |
| `0x20106ec0` | c_dabt_handler | Data-abort C part: switch on fault status, a few benign codes return, others spin | C |
| `0x20106f54` | c_pabt_handler | Prefetch-abort C part: switch on fault status, every case spins (b .) | C |
| `0x20106fe8` | c_undef_handler | Undef C part: if the opcode is a VFP/NEON coprocessor op (cp10/11) enable VFP via 0x20005500 and retry, else spin | C |
| `0x20107064` | sdhi_dma_setup | Renesas SD driver DMA: ch7 N0SA/N0DA/N0TB, CHCFG, DMARS3 high (SDHI0 MID 0x30) | I |
| `0x20107158` | sdhi_dma_start | ch7 SWRST/SETEN, polls CHSTAT | I |
| `0x20107200` | sdhi_dma_wait | ch7 polls CHSTAT EN/END, CRTB | I |
| `0x20107260` | sdhi_dma_next_set | ch7 N1SA/N1DA/N1TB register set swap | I |
| `0x201072b0` | sdhi_dma_next_set2 | ch7 N1 register set, CHCFG RSEL check | I |
| `0x2010731c` | sdhi_dma_poll_tc | ch7 CHSTAT.TC | I |
| `0x20107348` | sdhi_dma_clear_end | ch7 CHCTRL CLREND | I |
| `0x201073c4` | sdhi_dma_ack | ch7 CHCTRL /= 0x62 | I |
| `0x201073cc` | dmac_access_201073cc | touches DMAC x3 (not analysed further) | U |
| `0x201073d4` | sdhi0_sdio_isr | GIC 304 (SDHI0_1): sd_int_dm/sdio handler(0) 0x202e078c | C |
| `0x201073dc` | sdhi0_card_isr | GIC 302/303 (SDHI0_3 card detect, SDHI0_0 access): sd_int_handler(0) 0x202dc078 | C |
| `0x201073e4` | dmaint7_sdhi_isr | GIC 48: CHCTRL7 /= 0x62, signal RTOS event 0x20410a98 (0x202e5d04) | C |
| `0x20107400` | gpio_access_20107400 | touches GPIO x1 (not analysed further) | U |
| `0x20107c04` | sdhi0_module_init | STBCR12 (SDHI clocks on), P11_4 input; registers GIC 48 (DMAINT7), 302, 303, 304 prio 0x18 | I |
| `0x20108384` | sdhi0_module_stop | STBCR12 = 0xff (all SDHI clocks off) | C |
| `0x2010b57c` | vdc5_get_isr | Returns VDC5 ISR from table 0x20313894 [ch*23+type] | C |
| `0x2017f200` | vdc5_clock_off | STBCR9 bits 0-1 | I |
| `0x2017f2c4` | vdc5_module_on | STBCR9.MSTP91/90 clear, STBREQ2 bit 4 release | I |
| `0x2017f850` | lcd_pins_init | P3_8-15/P4_0-7 LCD0_DATA0-15, P11_12-15 LCD0_TCON2/1/0 and LCD0_CLK, CPLD +2 bit 1 | C |
| `0x2017f884` | cs2_gpio_access_2017f884 | touches GPIO x31, CS2_CPLD x3 (not analysed further) | U |
| `0x2017f9e4` | vdc5_clock_on | STBCR9 bits 0-1 clear | I |
| `0x2017fda8` | vdc5_module_on2 | Second copy | I |
| `0x201805f0` | vdc5_vline_irq_setup | Registers GR3_VLINE0 (78) / GR3_VLINE1 (102) from the Renesas VDC5 ISR table (0x2010b57c), prio 0x20 | C |
| `0x201806dc` | vdc5_vline_irq_teardown | Counterpart of vdc5_vline_irq_setup: for channel bits 0/1 disables GIC 78/102 and calls irq_register_handler(id, NULL); these are the 2 NULL stores among the 73 call sites (added by verifier) | C |
| `0x20181938` | openvg_module_on | STBCR10.MSTP100=0, STBREQ2/SWRSTCR3 reset sequence | C |
| `0x20181a5c` | openvg_module_off | STBCR10.MSTP100=1 | C |
| `0x20181ae8` | openvg_isr | GIC 130-133: calls the stored callback | C |
| `0x20181b00` | openvg_irq_register | Registers GIC 130-133 -> openvg_isr (prio 0x30), stores callback 0x20410d58 | C |
| `0x201861f8` | cs1_access_201861f8 | touches CS1_FPGA x1 (not analysed further) | U |
| `0x2018e290` | cs1_access_2018e290 | touches CS1_FPGA x1 (not analysed further) | U |
| `0x201c621c` | cs1_access_201c621c | touches CS1_FPGA x1 (not analysed further) | U |
| `0x201d7df4` | cs1_access_201d7df4 | touches CS1_FPGA x1 (not analysed further) | U |
| `0x201e66a8` | bsc_access_201e66a8 | touches BSC x1 (not analysed further) | U |
| `0x201faecc` | ether_soft_reset | ARSTR, EDMR SWR | C |
| `0x201faf18` | ether_pins_init | STBCR7.MSTP74=0, P3_3-6 ET_MDIO/RXCLK/RXER/RXDV (alt 2), P5_9 ET_MDC, P8_7 ET_COL, P10_0-11 (ET_* port 10 functions) | C |
| `0x201fb0f0` | ether_access_201fb0f0 | touches ETHER x2 (not analysed further) | U |
| `0x201fb180` | etheri_isr | GIC 359: EESR &= EESIPR, RX (0x201fb0f0), TX/err (0x201fb17c), ECSR link bits (0x201fb0ec) | C |
| `0x201fb1e8` | ether_hw_init | E-DMAC/E-MAC registers (bring-up gate 27); EESIPR; registers GIC 359 prio 0x18 | C |
| `0x201fb5a4` | ether_module_on | STBCR7.MSTP74=0, STBREQ2 bit 6 (ETHER bus) release, ECMR/... see lan-protocol.md | C |
| `0x201fb640` | ether_module_off | STBREQ2 bit 6, STBCR7.MSTP74=1 | C |
| `0x201fb69c` | ether_access_201fb69c | touches ETHER x4 (not analysed further) | U |
| `0x201fb7d0` | ether_access_201fb7d0 | touches ETHER x4 (not analysed further) | U |
| `0x201fb8b8` | ether_access_201fb8b8 | touches ETHER x3 (not analysed further) | U |
| `0x201fbca4` | ether_access_201fbca4 | touches ETHER x1 (not analysed further) | U |
| `0x201fbd4c` | ether_access_201fbd4c | touches ETHER x1 (not analysed further) | U |
| `0x201fbdf4` | ether_access_201fbdf4 | touches ETHER x1 (not analysed further) | U |
| `0x201fbfe8` | lan_phy_reset_pulse | P9_0 LAN_RSTL low then high (PSR9) | C |
| `0x201fc00c` | ether_access_201fc00c | touches ETHER x1 (not analysed further) | U |
| `0x2020bcec` | rspi0_stop | SPCR=0, STBCR10.MSTP107=1 | C |
| `0x2020bd24` | rspi0_idle_poll | SPCR=0xe8 (master, SPE, SPTIE, SPRIE), SPDR=0xff dummy | C |
| `0x2020bd40` | rspi0_spri_isr | GIC 271: reads SPDR byte; length byte -> arm DMA ch13 (RX, SPDR->0x206643a0) and ch14 (TX 0xff source 0x203c7820) | C |
| `0x2020c20c` | dmaint13_rspi0_rx_isr | GIC 54: frame received; CHCTRL13/14 /= 0x62, SPCR=8, parse frame | C |
| `0x2020c550` | rspi0_dma_send | Starts a full-duplex exchange: ch14 TX from 0x20664320, ch13 RX to 0x206643a0, DMARS6 high = 0x122 (SPRI0), SPCR=0xe8, waits SPSR.SPTEF | C |
| `0x2020c67c` | rspi0_init | STBCR10.MSTP107=0, P2_12-15 RSPCK0/SSL00/MOSI0/MISO0 (alt 2), SPCR=0, SPBR=3, SPCMD0=0xe78c (8-bit, /8 -> 1 MHz), ch13/14 CHCFG 0x00100265/0x0020026e, DMARS6 high cleared, DMARS7 low = 0x121 (SPTI0, ch14), register SPRI0 (271) and DMAINT13 (54) | C |
| `0x2020c850` | dvdsp_reset_assert | CPLD +0 /= 0x20 (DV DSP reset), clears ready | I |
| `0x2020c878` | dvdsp_link_off | CPLD +0 /= 0x08 when no band is in DV | I |
| `0x2020e280` | dvdsp_init_step | 13-step init; reads CPLD +0xa bit 1 (DSP request line) | C |
| `0x20210e3c` | dvdsp_req_poll | Reads CPLD +0xa bit 0 | I |
| `0x202124b0` | serial_scif_status | Reads SCFSR of SCIF1 or SCIF5 | I |
| `0x202124e8` | serial_scif_tx_byte | SCFTDR write + clear TEND/TDFE (SCIF1 or SCIF5) | I |
| `0x20212728` | serial_b_scif1_txi_isr | GIC 228: send from 0x20664592 ring, TIE off when empty | C |
| `0x202127bc` | data_scif5_txi_default | TX ring service for SCIF5 (default mode) | I |
| `0x202135e4` | serial_scif_tx_idle | Larger routine (28-byte frame; reads settings 0x204811ab and state 0x20411468) that among other things tests SCIF1/SCIF5 SCFSR TDFE and TEND. The name describes only that MMIO fragment, not the function | U |
| `0x20213ef8` | serial_b_scif1_tx_kick | First byte for SCIF1 | I |
| `0x2021406c` | data_scif5_tx_kick | First byte for SCIF5 | I |
| `0x202142bc` | serial_b_scif1_close | SCSCR=0 | C |
| `0x202143cc` | data_scif5_close | SCSCR=0 | C |
| `0x20214510` | serial_b_scif1_tx_last | Last byte, TIE off | I |
| `0x2021457c` | data_scif5_tx_last | Last byte, TIE off | I |
| `0x2021be50` | data_scif5_tx_byte2 | Frame-send start: if r0 != 0 tail-calls 0x2023c760, else copies the frame to 0x20665ded, enables GIC 244, writes the first byte to SCFTDR5, clears TDFE/TEND and sets SCSCR.TIE | I |
| `0x2021c7d4` | data_scif5_status2 | SCFSR5 (mode 2) | I |
| `0x2021df60` | data_scif5_txi_mode5 | TX service for mode 5 | I |
| `0x2022d3c0` | sync_serial_module_open | Opens the SCIF6 (and SCIF5-sync) module, buffers 0x206688d8/0x2066883c | I |
| `0x2022d864` | scif6_access_2022d864 | touches SCIF6 x1 (not analysed further) | U |
| `0x2022d8dc` | sync_scif6_send | SCSCR=0xa2 (TIE/TE/CKE1) | I |
| `0x2022d930` | scif6_access_2022d930 | touches SCIF6 x4 (not analysed further) | U |
| `0x2022d998` | scif6_access_2022d998 | touches SCIF6 x2 (not analysed further) | U |
| `0x2022d9e8` | sync_scif6_rx_only | SCSCR=2 | I |
| `0x2022d9fc` | sync_scif6_fifo_reset | SCFCR 4 then 0 | I |
| `0x2022da3c` | sync_scif6_rxi_isr | GIC 247: drain SCFRDR6 into the 5000-byte ring (index 0x2066a938+0x88) | C |
| `0x2022dafc` | sync_scif6_txi_isr | GIC 248: 8 bytes per interrupt from 0x2022e8f8 | C |
| `0x2022dc24` | sync_scif6_init | STBCR4.MSTP41=0, P11_0 SCK6/P11_1 TxD6/P11_2 RxD6 (alt 4), SCSMR=0x80 (clock sync), SCFCR=6/0, GIC 247/248 prio 0, 5000-byte RX ring 0x20669638 | C |
| `0x2022dd74` | sync_scif6_stop | Disables GIC 247/248, STBCR4.MSTP41=1 | C |
| `0x2022dda0` | sync_scif5_set_rate | SCSMR=0x82? / SCBRR=0xcf | I |
| `0x2022ddd8` | sync_scif5_init | STBCR4.MSTP42=0, P11_9 SCK5/P11_10 TxD5 (alt 3), SCSMR=0x80, SCFCR=6 (clock-sync transmit-only second use of SCIF5) | C |
| `0x2022dec4` | cpg_scif5_access_2022dec4 | touches SCIF5 x2, CPG x2 (not analysed further) | U |
| `0x2022dee4` | sync_scif5_send_byte | SCFTDR5, SCSCR=0x20 | I |
| `0x2022df08` | scif5_access_2022df08 | touches SCIF5 x2 (not analysed further) | U |
| `0x2022e474` | p11_0_read | PPR11 bit 0, waits MTU2 ch0 TGFA | U |
| `0x202e51f4` | civ_remote_bus_wait_setup | TIER_3.TGIED, clears IRQRR.2, SCSCR /= 0x78 | I |
| `0x202e56a8` | civ_remote_cbsy_tgi3d_isr | GIC 157: bus-idle timer: TGRD_3 += 0xf00, sample P3_0; when idle long enough re-enable IRQ2 and release the transmitter | C |
| `0x202e5788` | civ_remote_cbsy_irq2_isr | GIC 34 (P3_0 CBSY edge): in standby check P4_11 and wake; else TGRD_3 = TCNT_3+0xf00 (120 us), enable TGI3D, disable IRQ2 | C |
| `0x202e6760` | rtx_rt_psh_req (Thumb) | RTX PendSV request: writes 0x00010000 to GICD_SGIR (SGI0 to CPU0) unless the kernel is locked (cross-ref 01-boot-rtos; added by verifier) | C |
| `0x202e6a5c` | rtx_rt_sys_init (Thumb) | RTX kernel init; its tail sets SGI0 priority (write 0xff to IPRIORITYR byte 0, read back, minus 1: 0xf0) and enables SGI0 in ISENABLER0 (added by verifier) | C |
| `0x202e6b40` | rtx_tick_irq_enable (Thumb) | Calls os_tick_init, stores the returned ID (134), sets its priority the same way (0xf0) and enables it in ISENABLER (added by verifier) | C |
| `0x204088f8` | rza_io_reg_write8 | *reg = (*reg & ~mask) / (val<<shift) (Renesas RZA_IO_RegWrite_8) | C |
| `0x20408910` | rza_io_reg_write16 | 16-bit field write | C |
| `0x20408928` | rza_io_reg_write32 | 32-bit field write | C |
| `0x20408940` | rza_io_reg_read8 | (*reg & mask) >> shift | C |
| `0x20408950` | rza_io_reg_read16 | 16-bit field read | C |
| `0x20408960` | rza_io_reg_read32 | 32-bit field read | C |

## 14. Tables, globals and structures

| Address | Name | Type (size) | Meaning | Tag |
|---|---|---|---|---|
| `0x20005000` | exception_vector_table | u32 ldr-pc[8] + addr[8] (64) | ARM vectors at the image base; reset 0x20005060, undef 0x200050e0, svc 0x200056b4, pabt 0x20005154, dabt 0x2000518c, reserved, irq 0x200051cc, fiq loop | C |
| `0x204f49a8` | irq_handler_table | void(*[587])(u32 id) (2348) | IRQTable: one handler per GIC ID, filled by irq_register_handler | C |
| `0x20410a8c` | irq_count | u32 (4) | IRQCount = 587 (initialised data, copied from 0x20408970+0xa8c by the scatter loader; no writer): bound checked by irq_handler and irq_register_handler | C |
| `0x20411888` | irq_nest_level | u32 (4) | IRQNestLevel: ++ on IRQ entry, -- on exit (also used by the RTX SGI0/tick handlers) | C |
| `0x20313800` | gic_cpu_if_ptr | u32* (4) | Pointer to GICC base (0xe8202000) used by the RTX handlers for EOIR; 0x203137fc holds the GICD base | C |
| `0x207f1740` | exception_stack_top | stack (0) | Top of the UND/ABT/FIQ/IRQ/SYS stacks set in reset_handler (each 0x100 below the previous) | C |
| `0x20410000` | mtu2_ch0_owner_flags | u8[6] (6) | Busy flags for the six MTU2 ch0 one-shot timeouts A..F | C |
| `0x20410006` | tick_div2_counter | u8 (1) | Toggled every 250 us tick; odd/even work split | C |
| `0x20410008` | tick_counter | u32 (4) | Tick count; every 10th tick (2.5 ms) calls 0x20200c84 | C |
| `0x204107c0` | audio_run_flag | u8 (1) | SSIF pumps run from the tick only when set (audio-path.md) | C |
| `0x2041067a` | lan_tick_enable | u8 (1) | When set the tick calls 0x201fcd60 (LAN/remote audio) | I |
| `0x2041039a` | power_state | u8[0x10] (16) | Power state machine byte (3 = standby); +0xb power-key short/long flag; +0xe | C |
| `0x2041065e` | standby_flags | u8[2] (2) | Standby gating flags (gate 4); 0x2041065e also gates irq6_vbus_isr | C |
| `0x204b72c0` | fpga_job_queue | struct{u8 pad[4]; job[74] of 12 B; ... u8 tail@+0x378, head@+0x379} (896) | FPGA/port-10 register write queue serviced by TGI4C | C |
| `0x204b7660` | p10bus_waveform | u32[] (1308) | PSR10 words played by DMA ch10 (mask<<16/value): P10_12 clock, P10_13 data, P10_15 strobe | C |
| `0x204109b8` | p10bus_state | struct (32) | +0 / +2 busy flags, +0xa word count, +0x14 command buffer | C |
| `0x204671e0` | fpga_bulk_buffer | u8[40000] (40000) | DMA ch0 destination from the CS1 FIFO (DREQ0), copied by ch6 to SDRAM 0x0c2d99c0 | C |
| `0xc2d99c0` | fpga_bulk_sdram_dst | u8[40000] (40000) | DMA ch6 destination in SDRAM | C |
| `0x204b7c00` | scope_dma_buffer | u8[0x1dc] (476) | DMA ch1 destination: one 475-point scope sweep from a CS1 unit (+0x40) | C |
| `0x204b8020` | subcpu_link_buffer | struct (256) | SCIF3 sub-CPU TX block (DMA ch15 source) and RX state (+0x4c..+0x4e, data at +0x62+offset) | C |
| `0x206643a0` | dvdsp_rx_buffer | u8[] (128) | DMA ch13 destination (RSPI0 RX) | C |
| `0x20664320` | dvdsp_tx_buffer | u8[] (128) | DMA ch14 source (RSPI0 TX) | C |
| `0x203c7820` | dvdsp_ff_source | u8[] (64) | 0xff fill used as ch14 source while only receiving | I |
| `0x204270dc` | riic0_xfer_state | struct (96) | RIIC0 state machine: +0 state, +1 dir, +4 address, +8 len, +9 index, +0xa data, +0x4c buffer ptr, +0x50 flag | C |
| `0x204830a4` | riic1_xfer_state | struct (64) | RIIC1 (RTC) state machine | C |
| `0x2047a01c` | front_register_file | u8[32] (32) | Front-unit register file filled by front_scif4_rxi_isr (gate 11) | C |
| `0x204103c4` | front_tx_state | struct (8) | SCIF4 TX: +1 length, +2 index, +3 last byte/FD | C |
| `0x20470e51` | front_tx_buffer | u8[] (64) | SCIF4 TX payload | C |
| `0x204185f8` | civ_port_table | struct (512) | CI-V driver per-port state (+0x94 SCIF2 TX pending, +0x1fc SCIF0 TX pending) | I |
| `0x20418298` | civ_usb_rx_state | struct[] (384) | Per-port CI-V RX assembler (0x60*9 stride) | I |
| `0x2041006e` | civ_remote_bus_state | struct (16) | [REMOTE] bus collision/idle state for the CBSY handlers | I |
| `0x20410079` | civ_remote_flags | u8[8] (8) | [REMOTE] TX/collision flags | I |
| `0x2066a938` | sync_scif6_state | struct (144) | SCIF6 module: +0x88 RX write index, +0x8a, +0x8c; RX ring at 0x20669638 (5000 B) | C |
| `0x20669638` | sync_scif6_rx_ring | u8[5000] (5000) | SCIF6 receive ring | C |
| `0x20664592` | serial_b_tx_ring | u8[] (256) | SCIF1 TX ring (index 0x20411462/0x2041145c) | I |
| `0x204811ab` | settings_block_3 | u8[0xe57] (3671) | Settings RAM block; +0x8a LAN audio source, +0xa5 serial function of DATA/USB(B) | I |
| `0x20479f36` | pa_sensor_values | u16[5] (10) | 0x204799dc+0x55a..: FORL, REFL, ALCL (10-bit, TX only), IDL (12-bit), VDL (10-bit) from the ADC | C |
| `0x20410a2a` | tx_state_flags | u8 (1) | Bit 5 = transmitting (gates FORL/REFL/ALCL sampling) | I |
| `0x203135c4` | scif_baud_table | struct{u16 smr; u8 brr; u8 pad}[6] (24) | 4800/9600/19200/38400/57600/115200 at P1=64 MHz: (1,0x67),(0,0xcf),(0,0x67),(0,0x33),(0,0x22),(0,0x10) | C |
| `0x203135dc` | scim_baud_table | struct{u8 smr; u8 brr}[6] (12) | Same speeds for the SCIM channels | C |
| `0x203135e8` | scif_reg_ptrs | struct{u16*smr; u8*brr}[10] (80) | SCSMR/SCBRR addresses of SCIF0-7 and SCIM0-1 | C |
| `0x203137fc` | gic_base_ptrs | u32[2] (8) | GICD 0xe8201000, GICC 0xe8202000 | C |
| `0x20313894` | vdc5_isr_table | fn[2][23] (184) | Renesas VDC5 driver ISR table per channel and interrupt type | C |
| `0x20313ac0` | vdc5_reg_addr_tables | u32[] (3200) | Renesas VDC5 driver register-address tables (ch0 0xfcff74xx, ch1 0xfcff94xx) | C |
| `0x20314500` | vdc5_clut_ptrs | u32[5] (20) | Graphics CLUT tables 0xfcff6000/6400/6800/6c00/7000 | C |

## 15. Constants and limits of interest

| Constant | Value | Where | Tag |
|---|---|---|---|
| GIC IDs assumed | 608 (TYPER.ITLinesNumber forced to 0x12) | 0x20105be8 | C |
| Default GIC priority | 0x7c written (0xff read back as 0xf8, >>1), held as 0x78 | 0x20105e50 | C |
| RTX SGI0 / tick priority | 0xf7 written (read-back 0xf8 - 1), held as 0xf0 | 0x202e6a5c, 0x202e6b40 (Thumb) | C |
| IRQ handler table size | 587 (IRQCount) | 0x20410a8c | C |
| Binary point / PMR | 3 / 0xff | 0x20105ff4 | C |
| P0φ / P1φ | 32 MHz (OSTM constant 32e6) / 64 MHz (I) | 0x20005d4c | C / I |
| RTX tick | OSTM0 CMP 0x7d00 = 1 ms | 0x20106d60 | C |
| System tick | MTU2 TGRA_3 += 8000 = 250 us | 0x20005c74 | C |
| MTU2 ch0 timeout resolution | 0.5 us (P0/16), max 32.8 ms | 0x20005e28 | C |
| CI-V bus timers | USB 0x260 (19 us), [REMOTE] 0xf00 (120 us) | 0x20021e88, 0x202e5788 | C |
| Port-10 word rate | 32 MHz/13 = 2.46 MHz (TGRA_2 = 12, clear on match) | 0x2010237c | C |
| PDV wait at reset | 0x155cc00 OSTM1 counts = 0.7 s | 0x2006c430 | C |
| Power-on press | P1_5 low >= 90 ms (0x15f90 us) | 0x20068920 | C |
| FPGA bulk block | 40000 bytes (0x9c40) | 0x2006c538 | C |
| Scope block | 0x1dc bytes | 0x201030b8 | C |
| SCIF6 RX ring | 5000 bytes | 0x2022da3c | C |
| FPGA job queue | 74 entries of 12 bytes | 0x200fc62c | C |
| SCIF baud table | 4800..115200, BRR 0x67/cks1, 0xcf, 0x67, 0x33, 0x22, 0x10 | 0x203135c4 | C |
| SCIF3 | sync, BRR 7 = ~2 Mbit/s | 0x201047e0 | C / I (rate) |
| RSPI0 | SPBR 3, BRDV 3: 1 MHz | 0x2020c67c | C / I (rate) |
| RIIC0 | CKS 1, BRH 0x12, BRL 0x17: about 370 kHz | 0x2004f8cc | C / I (rate) |
| ADC | ADCSR 0x20bf: continuous scan AN0-7, CKS 2 | 0x200fb994 | C |
| PWM1 | cycle 0x3ff, PWCR 4 | 0x2005579c | C |
| SSIPMD_CIM | 0x4501 | 0x200e5a3c | C |
| WDT reset | WRCSR 0x5a5f, WTCNT 0xfe, WTCSR watchdog CKS=7 | 0x20068420 | C |
| Standby | STBCR1 0x80, WTCNT 0x5ab1, WTCSR 0xa518/0xa51e | 0x20068aac | C |

## 16. Open questions

1. **SCIF0 pins**: nothing found puts TxD0/RxD0 (P4_9/P4_10 alt 7) into alternative mode, yet
   SCIF0 is the working USB (A) CI-V port. Is there a table- or pointer-driven pin writer the
   scanner misses, or do the RIIC1 pins (P1_2/P1_3, also never muxed) point to the same thing?
   Verifier notes: the bootstrap image touches GPIO only through PIBC/port-9 offsets (the
   SPIBSC0 pins P9_2-7), so it does not mux P4 either. The IRQ0 pin P4_8 (alt 8) is also never
   muxed by found code, yet `board_gpio_defaults_off`/`_standby` deliberately *preserve* PMC4
   bit 8 (`&= 0x0100`) and `board_gpio_power_on` preserves bits 8 and 11, which suggests
   something else owns those bits. The other TxD0/RxD0 options (P2_14/15 alt 6, P6_9/10 alt 5)
   are used for RSPI0 and the data bus. Still [U].
2. **SCIF6 and the second SCIF5 mapping** (clock-synchronous on P11_0-2 and P11_9/10): which chip
   is the peer? It is called from 0x2006b43c (power-on) and 0x200170c0. The svc text has no nets
   for P11.
3. **What the DMA ch0/ch6 40000-byte blocks are** (FPGA FIFO via DREQ0 -> RAM -> SDRAM
   0x0c2d99c0), and why ch6's completion starts the port-10 channel. A waterfall image is the
   guess.
4. **P10_13**: the data net name, and which chips the CPLD +0xe values 1 and 4 select on the
   port-10 bus (cross-ref the FPGA/radio-core studies).
5. ~~**SGI0/OSTM0 priority**~~ Resolved by the verifier: the Thumb RTX kernel writes both directly
   (0x202e6a5c and 0x202e6b40; see section 2), held as 0xf0. Still the lowest in use.
6. **P8_12** (= NOT VBUS, cleared at power-off), **P9_1** (set before SD use), **P11_3** (low
   while sending on [REMOTE]), **P11_4/P11_5**, **P0_4**: net names unknown.
7. **SYSCR2 page-4 write-protect before a watchdog reset**: what in 0x20800000-0x209FFFFF must
   survive (or be shielded) across the reset?
8. **VDC5 channel 1**: both channels are clocked and GR3_VLINE1 is registered. Is ch1 really
   driving anything (second layer, or a capture path)?
9. **CPLD register meanings** beyond configuration and DV-DSP lines (+0 bit 4 poll strobe, +4
   bits 0-3, +6 bit 5): front-panel/key matrix? The tick calls the +0/+4 poll every 500 us.
10. **SCIF5 serial-function modes 2, 4, 5** and which protocol each handler (0x2021df54,
    0x2001df3c, 0x2021dfac) speaks (CI-V/DV data/GPS out?): cross-ref CI-V study.
11. **TGI1A/B callback users** (callers of 0x200fbbf4) and their CPLD +4 bit 2/3 sampling.
12. **P0φ/P1φ**: confirm FRQCR and the clock mode from the bootstrap; every baud and bit-rate
    figure above assumes P1φ = 64 MHz.

## Appendix A. MMIO cross-reference (every resolved register access)

Generated by `appendix.py` from the scanner's output: physical register, then each function with
R/W and, where the value could be resolved, the constant or the bits set/cleared. Literal
false positives (MD5/CRC constants, Thumb opcode words that look like CS2/XIP addresses) are
excluded. Accesses through computed bases (the Renesas VDC5/SD/ETHER drivers' structure
pointers) are only partly present.

### GIC

| Address | Register | Accesses (function, R/W, value) |
|---|---|---|
| `0xe8201000` | GICD_CTLR | 0x20105bc0R, 0x20105bc0W set 0x1, 0x20105bd4R, 0x20105bd4W clr 0x1 |
| `0xe8201004` | GICD_TYPER | 0x20105be8R |
| `0xe8201008` | GICD_IIDR | 0x20105be8R |
| `0xe8201300` | GICD_ISACTIVER[0] | 0x200051ccR |
| `0xe8201400` | GICD_IPRIORITYR[0] | 0x200051ccR, 0x200051ccW |
| `0xe8201c04` | GICD_ICFGR[1] | 0x20105e50W |
| `0xe8201c08` | GICD_ICFGR[2] | 0x20105e50W=0xfffd5555 |
| `0xe8201c0c` | GICD_ICFGR[3] | 0x20105e50W |
| `0xe8201c10` | GICD_ICFGR[4] | 0x20105e50W=0x55555555 |
| `0xe8201c14` | GICD_ICFGR[5] | 0x20105e50W=0x55555555 |
| `0xe8201c18` | GICD_ICFGR[6] | 0x20105e50W=0x55555555 |
| `0xe8201c1c` | GICD_ICFGR[7] | 0x20105e50W=0x55555555 |
| `0xe8201c20` | GICD_ICFGR[8] | 0x20105e50W, 0x20105e50W=0x5555f555 |
| `0xe8201c24` | GICD_ICFGR[9] | 0x20105e50W, 0x20105e50W=0x55555555 |
| `0xe8201c28` | GICD_ICFGR[10] | 0x20105e50W, 0x20105e50W=0x55555555 |
| `0xe8201c2c` | GICD_ICFGR[11] | 0x20105e50W |
| `0xe8201c30` | GICD_ICFGR[12] | 0x20105e50W |
| `0xe8201c34` | GICD_ICFGR[13] | 0x20105e50W, 0x20105e50W=0x5555f555 |
| `0xe8201c38` | GICD_ICFGR[14] | 0x20105e50W, 0x20105e50W=0x55555555 |
| `0xe8201c3c` | GICD_ICFGR[15] | 0x20105e50W, 0x20105e50W=0x55555555 |
| `0xe8201c40` | GICD_ICFGR[16] | 0x20105e50W, 0x20105e50W=0x55555555 |
| `0xe8201c44` | GICD_ICFGR[17] | 0x20105e50W |
| `0xe8201c48` | GICD_ICFGR[18] | 0x20105e50W |
| `0xe8201c4c` | GICD_ICFGR[19] | 0x20105e50W, 0x20105e50W=0x55555555 |
| `0xe8201c50` | GICD_ICFGR[20] | 0x20105e50W |
| `0xe8201c54` | GICD_ICFGR[21] | 0x20105e50W=0x5f55557f |
| `0xe8201c58` | GICD_ICFGR[22] | 0x20105e50W=0xfd55555f |
| `0xe8201c5c` | GICD_ICFGR[23] | 0x20105e50W |
| `0xe8201c60` | GICD_ICFGR[24] | 0x20105e50W, 0x20105e50W=0x55555555 |
| `0xe8201c64` | GICD_ICFGR[25] | 0x20105e50W, 0x20105e50W=0x55555555 |
| `0xe8201c68` | GICD_ICFGR[26] | 0x20105e50W, 0x20105e50W=0x55555555 |
| `0xe8201c6c` | GICD_ICFGR[27] | 0x20105e50W, 0x20105e50W=0x55555555 |
| `0xe8201c70` | GICD_ICFGR[28] | 0x20105e50W, 0x20105e50W=0x55555555 |
| `0xe8201f00` | GICD_SGIR | 0x20105e2cW |
| `0xe8202000` | GICC_CTLR | 0x20105c88R, 0x20105c88W set 0x1, 0x20105c9cR, 0x20105c9cW clr 0x1 |
| `0xe8202004` | GICC_PMR | 0x20105dccW |
| `0xe8202008` | GICC_BPR | 0x20105ddcR, 0x20105ddcW |
| `0xe820200c` | GICC_IAR | 0x200051ccR, 0x20105c9cR |
| `0xe8202010` | GICC_EOIR | 0x20105c9cW |
| `0xe8202018` | GICC_HPPIR | 0x200051ccR |

### INTC

| Address | Register | Accesses (function, R/W, value) |
|---|---|---|
| `0xfcfef802` | INTC.ICR1 | 0x2001f1e0W bits 0x0 mask 0x20, 0x2001f1e0W bits 0x10 mask 0x10, 0x200209bcW bits 0x0 mask 0x2, 0x200209bcW bits 0x1 mask 0x1, 0x20068508W bits 0x0 mask 0x40, 0x20068508W bits 0x0 mask 0x80, 0x200686d4W bits 0x0 mask 0x1, 0x200686d4W bits 0x0 mask 0x2, 0x2006874cW bits 0x0 mask 0x10, 0x2006874cW bits 0x0 mask 0x20, 0x20068820W bits 0x0 mask 0x1000, 0x20068820W bits 0x0 mask 0x2000, 0x20068820W bits 0x1000 mask 0x1000, 0x200689acW bits 0x0 mask 0x400, 0x200689acW bits 0x0 mask 0x800, 0x200689acW bits 0x400 mask 0x400, 0x20068aacW bits 0x0 mask 0x40, 0x20068aacW bits 0x0 mask 0x80, 0x200ca5d0W bits 0x0 mask 0x100, 0x200ca5d0W bits 0x0 mask 0x200, 0x200ca5d0W bits 0x100 mask 0x100, 0x200ca708W bits 0x0 mask 0x100, 0x200ca708W bits 0x0 mask 0x200 |
| `0xfcfef804` | INTC.IRQRR | 0x2001fb14W bits 0x0 mask 0x4, 0x2001fbb4R, 0x20020544W bits 0x0 mask 0x1, 0x20021608W bits 0x0 mask 0x1, 0x20021664R, 0x20021894R, 0x20021894W bits 0x0 mask 0x1, 0x20021e88W bits 0x0 mask 0x1, 0x200684c4W bits 0x0 mask 0x8, 0x20068508W bits 0x0 mask 0x8, 0x200687c4W bits 0x0 mask 0x40, 0x20068920W bits 0x0 mask 0x20, 0x20068dbcW bits 0x0 mask 0x10, 0x20068f54W bits 0x0 mask 0x10, 0x2006c334W bits 0x0 mask 0x8, 0x200cb2b4R, 0x200cb2b4W bits 0x0 mask 0x10, 0x202e51f4W bits 0x0 mask 0x4 |

### CPG

| Address | Register | Accesses (function, R/W, value) |
|---|---|---|
| `0xfcfe0010` | CPG.FRQCR | 0x20068f54R, 0x20068f54W set 0x1000 clr 0x2000, 0x20068f54W set 0x3000 |
| `0xfcfe0020` | CPG.STBCR1 | 0x20068aacR, 0x20068aacW, 0x20068aacW=0x80 |
| `0xfcfe0034` | CPG.STBREQ2 | 0x2017f2c4R, 0x2017f2c4W set 0x10, 0x2017fda8R, 0x2017fda8W set 0x10, 0x20181938R, 0x20181938W clr 0x1, 0x201fb5a4R, 0x201fb5a4W clr 0x40, 0x201fb640R, 0x201fb640W set 0x40 |
| `0xfcfe0044` | CPG.STBACK2 | 0x2017f2c4R, 0x2017fda8R, 0x20181938R, 0x201fb5a4R, 0x201fb640R |
| `0xfcfe0404` | CPG.SYSCR2 | 0x20068420R, 0x20068420W=0xef |
| `0xfcfe0420` | CPG.STBCR3 | 0x20005bb4W bits 0x0 mask 0x8, 0x2005579cW bits 0x0 mask 0x1, 0x20055860W bits 0x1 mask 0x1, 0x200fb994W bits 0x0 mask 0x2, 0x200fba34W bits 0x2 mask 0x2 |
| `0xfcfe0424` | CPG.STBCR4 | 0x2001f1e0W bits 0x0 mask 0x20, 0x200209bcW bits 0x0 mask 0x80, 0x20030c18W bits 0x0 mask 0x4, 0x20030fb8W bits 0x0 mask 0x40, 0x20031084W bits 0x4 mask 0x4, 0x20031098W bits 0x40 mask 0x40, 0x2007b8fcW bits 0x0 mask 0x8, 0x2007bbb4W bits 0x8 mask 0x8, 0x201047e0W bits 0x0 mask 0x10, 0x20104a2cW bits 0x10 mask 0x10, 0x2022dc24W bits 0x0 mask 0x2, 0x2022dd74W bits 0x2 mask 0x2, 0x2022ddd8W bits 0x0 mask 0x4, 0x2022dec4W bits 0x4 mask 0x4 |
| `0xfcfe0428` | CPG.STBCR5 | 0x20005ae4R, 0x20005ae4W clr 0x1, 0x20005b10R, 0x20005b10W set 0x1, 0x200683c0W bits 0x2 mask 0x2, 0x200683f0W bits 0x0 mask 0x2, 0x2006c430R, 0x2006c430W clr 0x1, 0x2006c430W set 0x1, 0x20106d4cR, 0x20106d4cW clr 0x2 |
| `0xfcfe042c` | CPG.STBCR6 | 0x200fb994W bits 0x0 mask 0x80, 0x200fba34W bits 0x80 mask 0x80 |
| `0xfcfe0430` | CPG.STBCR7 | 0x201faf18R, 0x201faf18W clr 0x10, 0x201faf18W set 0x10, 0x201fb5a4R, 0x201fb5a4W clr 0x10, 0x201fb640R, 0x201fb640W set 0x10 |
| `0xfcfe0434` | CPG.STBCR8 | 0x200e5a3cW bits 0x0 mask 0x2 |
| `0xfcfe0438` | CPG.STBCR9 | 0x2004f864W bits 0x80 mask 0x80, 0x2004f8ccW bits 0x0 mask 0x80, 0x2005be40R, 0x2005be40W bits 0x0 mask 0x4, 0x200cad84W bits 0x0 mask 0x40, 0x200cb1fcW bits 0x40 mask 0x40, 0x20100e48R, 0x20100e48W bits 0x0 mask 0x4, 0x20100fb8R, 0x20100fb8W bits 0x4 mask 0x4, 0x2017f200R, 0x2017f200W clr 0x3, 0x2017f2c4R, 0x2017f2c4W set 0x1, 0x2017f9e4R, 0x2017f9e4W clr 0x3, 0x2017fda8R, 0x2017fda8W set 0x1 |
| `0xfcfe043c` | CPG.STBCR10 | 0x20181938R, 0x20181938W clr 0x1, 0x20181a5cR, 0x20181a5cW set 0x1, 0x2020bcecW bits 0x80 mask 0x80, 0x2020c67cW bits 0x0 mask 0x80 |
| `0xfcfe0440` | CPG.STBCR11 | 0x200e5a3cW bits 0x0 mask 0x37, 0x200e647cW bits 0x37 mask 0x37 |
| `0xfcfe0444` | CPG.STBCR12 | 0x20107c04R, 0x20107c04W, 0x20108384W=0xff |
| `0xfcfe0468` | CPG.SWRSTCR3 | 0x20181938R, 0x20181938W clr 0x4, 0x20181938W set 0x4 |

### WDT

| Address | Register | Accesses (function, R/W, value) |
|---|---|---|
| `0xfcfe0000` | WDT.WTCSR | 0x20068420W=0xa55f, 0x20068420W=0xa57f, 0x20068478W=0xa55f, 0x20068478W=0xa57f, 0x20068aacW, 0x20068aacW=0xa518, 0x20068aacW=0xa51e |
| `0xfcfe0002` | WDT.WTCNT | 0x20068420W=0x5afe, 0x20068478W=0x5afe, 0x20068aacW=0x5ab1 |
| `0xfcfe0004` | WDT.WRCSR | 0x20068420W, 0x20068420W=0x5a5f, 0x20068478W=0x5a5f, 0x2006b70cR |

### PL310

| Address | Register | Accesses (function, R/W, value) |
|---|---|---|
| `0x3ffff000` | PL310.CACHE_ID | 0x20106c20R |
| `0x3ffff004` | PL310.CACHE_TYPE | 0x20106c20R |
| `0x3ffff100` | PL310.CTRL | 0x20106cc8W=0x0, 0x20106cc8W=0x1 |
| `0x3ffff104` | PL310.AUX_CTRL | 0x20106c38R, 0x20106c80R |
| `0x3ffff220` | PL310.?0x220 | 0x20106cc8W=0x0 |
| `0x3ffff730` | PL310.SYNC | 0x20106c10W=0x0, 0x20106cc8W=0x0 |
| `0x3ffff770` | PL310.INV_PA | 0x20106cc8W |
| `0x3ffff77c` | PL310.INV_WAY | 0x20106c38R, 0x20106c38W |
| `0x3ffff7b0` | PL310.CLEAN_PA | 0x20106cc8W |
| `0x3ffff7f0` | PL310.CLEAN_INV_PA | 0x20106cc8W |
| `0x3ffff7fc` | PL310.CLEAN_INV_WAY | 0x20106c80R, 0x20106c80W |
| `0x3ffff900` | PL310.D_LOCKDOWN0 | 0x20106cc8W=0x0 |
| `0x3fffff40` | PL310.DEBUG_CTRL | 0x20106cc8W=0x0 |
| `0x3fffff80` | PL310.POWER_CTRL | 0x20068aacR, 0x20068aacW |

### AXI

| Address | Register | Accesses (function, R/W, value) |
|---|---|---|
| `0xfcfe1a10` | AXIBUSCTL3 | 0x200fff20W=0xf000f0f |
| `0xfcfe1a14` | AXIBUSCTL4 | 0x200fff20W |
| `0xfcfe1a18` | AXIBUSCTL5 | 0x200fff20W |
| `0xfcfe1a1c` | AXIBUSCTL6 | 0x200fff20W |

### BSC

| Address | Register | Accesses (function, R/W, value) |
|---|---|---|
| `0x3fffc000` | BSC.CMNCR | 0x200fffa4W=0x101b |
| `0x3fffc008` | BSC.CS1BCR | 0x200ffee0W=0x14890c00 |
| `0x3fffc00c` | BSC.CS2BCR | 0x200fff00W=0x12490a00 |
| `0x3fffc010` | BSC.CS3BCR | 0x200fff20W=0x4c00 |
| `0x3fffc02c` | BSC.CS1WCR | 0x200ffee0W=0x401c1 |
| `0x3fffc030` | BSC.CS2WCR | 0x200fff00W=0x140 |
| `0x3fffc034` | BSC.CS3WCR | 0x200fff20W=0x2492 |
| `0x3fffc04c` | BSC.SDCR | 0x200fff20W=0x808, 0x20100288W bits 0xc00 mask 0xc00, 0x2010029cW bits 0x800 mask 0xc00 |
| `0x3fffc050` | BSC.RTCSR | 0x200fff20W |
| `0x3fffc054` | BSC.RTCNT | 0x200fff20W, 0x2010029cW |
| `0x3fffc058` | BSC.RTCOR | 0x200fff20W=0xa55a00fa, 0x2010029cR |
| `0x3fffc064` | BSC.+0x64 | 0x200ffee0W=0x0 |
| `0x3fffc068` | BSC.+0x68 | 0x200fff00W=0x0 |
| `0x3fffc06c` | BSC.+0x6c | 0x200fff20W=0x0 |
| `0x3fffc084` | BSC.+0x84 | 0x200fffa4W=0x0 |

### GPIO

| Address | Register | Accesses (function, R/W, value) |
|---|---|---|
| `0xfcfe3004` | GPIO.P1 | 0x201002ccR, 0x201002ccW set 0x1 clr 0xdffe, 0x20100608R, 0x20100608W, 0x20100954R, 0x20100954W set 0x1 clr 0xdffe |
| `0xfcfe3008` | GPIO.P2 | 0x201002ccW=0x2020, 0x20100608W=0x7024, 0x20100954W=0x2020 |
| `0xfcfe300c` | GPIO.P3 | 0x201002ccR, 0x201002ccW clr 0xff06, 0x20100608R, 0x20100608W clr 0xff00, 0x20100954R, 0x20100954W clr 0xff06 |
| `0xfcfe3010` | GPIO.P4 | 0x201002ccR, 0x201002ccW clr 0xfeff, 0x20100608R, 0x20100608W clr 0xf6ff, 0x20100954R, 0x20100954W clr 0xfeff |
| `0xfcfe3014` | GPIO.P5 | 0x20100954R |
| `0xfcfe3104` | GPIO.PSR1 | 0x2004f598W=0x10001, 0x2004f670W, 0x2004f7a8W=0x10001, 0x2004fcc0W=0x10001, 0x20051c68W |
| `0xfcfe3108` | GPIO.PSR2 | 0x2005bdc4W, 0x2005bdc4W=0x100000, 0x2006bdf0W=0x40000, 0x201010ccW, 0x201010ccW=0x100000 |
| `0xfcfe3114` | GPIO.PSR5 | 0x2005d658W=0x400000, 0x2005d918W=0x200000, 0x2005dab0W=0x80000, 0x2005dab0W=0x80008, 0x2006bdf0W=0x400000, 0x20100d7cW=0x400040, 0x20104168W=0x200020, 0x20104168W=0x80008, 0x201042ecW=0x200000, 0x2010453cW=0x80000, 0x201045c8W=0x80008 |
| `0xfcfe3120` | GPIO.PSR8 | 0x200687c4W, 0x20068aacW=0x4000000, 0x2006bdf0W=0x10000000, 0x2006bdf0W=0x4000000, 0x20100608W=0x4000400, 0x20105920W=0x10001000 |
| `0xfcfe3124` | GPIO.PSR9 | 0x2006a20cW=0x20002, 0x201fbfe8W, 0x201fbfe8W=0x10001 |
| `0xfcfe312c` | GPIO.PSR11 | 0x2001ff60W=0x80000 |
| `0xfcfe3200` | GPIO.PPR0 | 0x2005d918R, 0x201042ecR |
| `0xfcfe3204` | GPIO.PPR1 | 0x200513c4R, 0x200687c4R, 0x20068920R, 0x20079de8R, 0x200ff550R, 0x201002ccR, 0x20105a9cR |
| `0xfcfe3208` | GPIO.PPR2 | 0x200e6158R |
| `0xfcfe320c` | GPIO.PPR3 | 0x2001fbb4R, 0x2006ad90R, 0x2006ae0cR, 0x2006ae64R, 0x202e51f4R |
| `0xfcfe3210` | GPIO.PPR4 | 0x20020544R, 0x20021664R, 0x20021e08R, 0x20068920R, 0x2006b70cR, 0x2006c03cR, 0x2006c430R, 0x200b8c74R, 0x200b9048R, 0x200b9694R |
| `0xfcfe3214` | GPIO.PPR5 | 0x2005dab0R, 0x20104a58R, 0x20104d98R |
| `0xfcfe322c` | GPIO.PPR11 | 0x2000e428R, 0x2022e474R |
| `0xfcfe3304` | GPIO.PM1 | 0x2004f598W bits 0x2 mask 0x2, 0x2004f670W bits 0x0 mask 0x2, 0x2004f704W bits 0x0 mask 0x2, 0x2004f704W bits 0x2 mask 0x2, 0x2004f7a8W bits 0x2 mask 0x2, 0x200cad84W bits 0x4 mask 0x4, 0x201002ccR, 0x201002ccW, 0x20100954R, 0x20100954W |
| `0xfcfe3308` | GPIO.PM2 | 0x2005bdc4W bits 0x0 mask 0x10, 0x201002ccW=0xff73, 0x20100954W=0xff73, 0x201010ccW bits 0x0 mask 0x10 |
| `0xfcfe330c` | GPIO.PM3 | 0x201002ccR, 0x201002ccW set 0x6 clr 0xff00, 0x20100954R, 0x20100954W set 0x6 clr 0xff00 |
| `0xfcfe3310` | GPIO.PM4 | 0x201002ccR, 0x201002ccW set 0xfe00 clr 0xff, 0x20100954R, 0x20100954W set 0xfe00 clr 0xff |
| `0xfcfe3314` | GPIO.PM5 | 0x2005d7e8W bits 0x0 mask 0x8, 0x2007b8fcR, 0x2007b8fcW clr 0x1, 0x2007b8fcW set 0x1, 0x20104038W bits 0x0 mask 0x8 |
| `0xfcfe332c` | GPIO.PM11 | 0x2001ff60R, 0x2001ff60W clr 0x8, 0x20107c04W bits 0x10 mask 0x10 |
| `0xfcfe3400` | GPIO.PMC0 | 0x201002ccW=0x0, 0x20100608W=0x0, 0x20100954W |
| `0xfcfe3404` | GPIO.PMC1 | 0x2004fc54W bits 0x1 mask 0x1, 0x2004fc54W bits 0x2 mask 0x2, 0x20068820R, 0x20068820W set 0x40, 0x200689acR, 0x200689acW set 0x20, 0x2006c538R, 0x2006c538W set 0x100, 0x200ca5d0R, 0x200ca5d0W set 0x10, 0x200fb994W bits 0x5e00 mask 0x5e00, 0x200fffa4W bits 0x2000 mask 0x2000, 0x201002ccR, 0x201002ccW clr 0xdfff, 0x20100608R, 0x20100608W, 0x20100954R, 0x20100954W clr 0xdfff |
| `0xfcfe3408` | GPIO.PMC2 | 0x2005be40W bits 0x33 mask 0x33, 0x200e5a3cW bits 0xf40 mask 0xf40, 0x201002ccW=0x0, 0x20100608W=0x0, 0x20100954W, 0x20100e48W bits 0x33 mask 0x33, 0x20100fb8W bits 0x0 mask 0x33, 0x2020c67cW bits 0xf000 mask 0xf000 |
| `0xfcfe340c` | GPIO.PMC3 | 0x2001efd0W bits 0x6 mask 0x6, 0x2001f1e0W bits 0x1 mask 0x1, 0x200fffa4W bits 0x80 mask 0x80, 0x201002ccR, 0x201002ccW clr 0xff06, 0x20100608R, 0x20100608W clr 0xff00, 0x20100954R, 0x20100954W clr 0xff06, 0x2017f884R, 0x2017f884W set 0xff00, 0x201faf18R, 0x201faf18W set 0x78 |
| `0xfcfe3410` | GPIO.PMC4 | 0x20030fb8W bits 0x3000 mask 0x3000, 0x20068508R, 0x20068508W set 0x800, 0x200e5a3cW bits 0xc000 mask 0xc000, 0x201002ccR, 0x201002ccW clr 0xfeff, 0x20100608R, 0x20100608W clr 0xf6ff, 0x20100954R, 0x20100954W clr 0xfeff, 0x2017f884R, 0x2017f884W set 0xff |
| `0xfcfe3414` | GPIO.PMC5 | 0x2007b8fcR, 0x2007b8fcW set 0x3, 0x200fffa4W bits 0x100 mask 0x100, 0x201047e0W bits 0x14 mask 0x14, 0x201faf18R, 0x201faf18W set 0x200 |
| `0xfcfe3418` | GPIO.PMC6 | 0x200fffa4W bits 0xffff mask 0xffff |
| `0xfcfe341c` | GPIO.PMC7 | 0x200fffa4W bits 0xfffe mask 0xfffe |
| `0xfcfe3420` | GPIO.PMC8 | 0x20030c18W bits 0x2800 mask 0x2800, 0x2005579cR, 0x2005579cW, 0x200e5a3cW bits 0x4000 mask 0x4000, 0x200fffa4W bits 0x7f mask 0x7f, 0x201faf18R, 0x201faf18W set 0x80 |
| `0xfcfe3428` | GPIO.PMC10 | 0x200e5a3cW bits 0x4000 mask 0x4000 |
| `0xfcfe342c` | GPIO.PMC11 | 0x2017f884R, 0x2017f884W set 0xf000, 0x2022dc24W bits 0x7 mask 0x7, 0x2022ddd8W bits 0x600 mask 0x600 |
| `0xfcfe3504` | GPIO.PFC1 | 0x20068820R, 0x20068820W set 0x40, 0x200689acR, 0x200689acW set 0x20, 0x2006c538R, 0x2006c538W set 0x100, 0x200ca5d0R, 0x200ca5d0W set 0x10, 0x200fb994W bits 0x0 mask 0x5e00, 0x200fffa4W bits 0x2000 mask 0x2000 |
| `0xfcfe3508` | GPIO.PFC2 | 0x2005be40W bits 0x3 mask 0x33, 0x200e5a3cW bits 0xf40 mask 0xf40, 0x20100e48W bits 0x3 mask 0x33, 0x20100fb8W bits 0x0 mask 0x33, 0x2020c67cW bits 0xf000 mask 0xf000 |
| `0xfcfe350c` | GPIO.PFC3 | 0x2001efd0W bits 0x6 mask 0x6, 0x2001f1e0W bits 0x0 mask 0x1, 0x200fffa4W bits 0x0 mask 0x80, 0x2017f884R, 0x2017f884W clr 0xff00, 0x201faf18R, 0x201faf18W set 0x78 |
| `0xfcfe3510` | GPIO.PFC4 | 0x20030fb8W bits 0x0 mask 0x3000, 0x20068508R, 0x20068508W set 0x800, 0x200e5a3cW bits 0xc000 mask 0xc000, 0x2017f884R, 0x2017f884W clr 0xff |
| `0xfcfe3514` | GPIO.PFC5 | 0x2005d7e8W bits 0x0 mask 0x8, 0x2007b8fcR, 0x2007b8fcW clr 0x3, 0x200fffa4W bits 0x100 mask 0x100, 0x20104038W bits 0x0 mask 0x8, 0x201047e0W bits 0x0 mask 0x14, 0x201faf18R, 0x201faf18W set 0x200 |
| `0xfcfe3518` | GPIO.PFC6 | 0x200fffa4W bits 0x0 mask 0xffff |
| `0xfcfe351c` | GPIO.PFC7 | 0x200fffa4W bits 0x0 mask 0xfffe |
| `0xfcfe3520` | GPIO.PFC8 | 0x20030c18W bits 0x0 mask 0x2800, 0x2005579cR, 0x2005579cW, 0x200e5a3cW bits 0x4000 mask 0x4000, 0x200fffa4W bits 0x0 mask 0x7f, 0x201faf18R, 0x201faf18W clr 0x80 |
| `0xfcfe3528` | GPIO.PFC10 | 0x200e5a3cW bits 0x4000 mask 0x4000, 0x201faf18R, 0x201faf18W |
| `0xfcfe352c` | GPIO.PFC11 | 0x2017f884R, 0x2017f884W clr 0xf000, 0x2022dc24W bits 0x7 mask 0x7, 0x2022ddd8W bits 0x0 mask 0x600 |
| `0xfcfe3604` | GPIO.PFCE1 | 0x20068820R, 0x20068820W set 0x40, 0x200689acR, 0x200689acW set 0x20, 0x2006c538R, 0x2006c538W set 0x100, 0x200ca5d0R, 0x200ca5d0W set 0x10, 0x200fb994W bits 0x0 mask 0x5e00, 0x200fffa4W bits 0x2000 mask 0x2000 |
| `0xfcfe3608` | GPIO.PFCE2 | 0x2005be40W bits 0x3 mask 0x33, 0x200e5a3cW bits 0xf40 mask 0xf40, 0x20100e48W bits 0x3 mask 0x33, 0x20100fb8W bits 0x0 mask 0x33, 0x2020c67cW bits 0x0 mask 0xf000 |
| `0xfcfe360c` | GPIO.PFCE3 | 0x2001efd0W bits 0x6 mask 0x6, 0x2001f1e0W bits 0x1 mask 0x1, 0x200fffa4W bits 0x80 mask 0x80, 0x2017f884R, 0x2017f884W clr 0xff00, 0x201faf18R, 0x201faf18W clr 0x78 |
| `0xfcfe3610` | GPIO.PFCE4 | 0x20030fb8W bits 0x3000 mask 0x3000, 0x20068508R, 0x20068508W set 0x800, 0x200e5a3cW bits 0x0 mask 0xc000, 0x2017f884R, 0x2017f884W clr 0xff |
| `0xfcfe3614` | GPIO.PFCE5 | 0x2007b8fcR, 0x2007b8fcW clr 0x3, 0x200fffa4W bits 0x0 mask 0x100, 0x201047e0W bits 0x0 mask 0x14, 0x201faf18R, 0x201faf18W clr 0x200 |
| `0xfcfe3618` | GPIO.PFCE6 | 0x200fffa4W bits 0x0 mask 0xffff |
| `0xfcfe361c` | GPIO.PFCE7 | 0x200fffa4W bits 0x0 mask 0xfffe |
| `0xfcfe3620` | GPIO.PFCE8 | 0x20030c18W bits 0x0 mask 0x2800, 0x2005579cR, 0x2005579cW, 0x200e5a3cW bits 0x4000 mask 0x4000, 0x200fffa4W bits 0x0 mask 0x7f, 0x201faf18R, 0x201faf18W clr 0x80 |
| `0xfcfe3628` | GPIO.PFCE10 | 0x200e5a3cW bits 0x0 mask 0x4000, 0x201faf18R, 0x201faf18W |
| `0xfcfe362c` | GPIO.PFCE11 | 0x2017f884R, 0x2017f884W clr 0xf000, 0x2022dc24W bits 0x7 mask 0x7, 0x2022ddd8W bits 0x600 mask 0x600 |
| `0xfcfe3804` | GPIO.PMSR1 | 0x200503e0W=0x20000, 0x200509dcW=0x20002, 0x20050fa4W, 0x20051c68W, 0x20051c68W=0x10000 |
| `0xfcfe3a04` | GPIO.PFCAE1 | 0x20068820R, 0x20068820W clr 0x40, 0x200689acR, 0x200689acW clr 0x20, 0x2006c538R, 0x2006c538W clr 0x100, 0x200ca5d0R, 0x200ca5d0W clr 0x10, 0x200fb994W bits 0x0 mask 0x5e00, 0x200fffa4W bits 0x0 mask 0x2000 |
| `0xfcfe3a08` | GPIO.PFCAE2 | 0x2005be40W bits 0x30 mask 0x33, 0x200e5a3cW bits 0x0 mask 0xf40, 0x20100e48W bits 0x30 mask 0x33, 0x20100fb8W bits 0x0 mask 0x33, 0x2020c67cW bits 0x0 mask 0xf000 |
| `0xfcfe3a0c` | GPIO.PFCAE3 | 0x2001efd0W bits 0x0 mask 0x6, 0x2001f1e0W bits 0x0 mask 0x1, 0x200fffa4W bits 0x80 mask 0x80, 0x2017f884R, 0x2017f884W clr 0xff00, 0x201faf18R, 0x201faf18W clr 0x78 |
| `0xfcfe3a10` | GPIO.PFCAE4 | 0x20030fb8W bits 0x3000 mask 0x3000, 0x20068508R, 0x20068508W set 0x800, 0x200e5a3cW bits 0xc000 mask 0xc000, 0x2017f884R, 0x2017f884W clr 0xff |
| `0xfcfe3a14` | GPIO.PFCAE5 | 0x2007b8fcR, 0x2007b8fcW set 0x3, 0x200fffa4W bits 0x100 mask 0x100, 0x201047e0W bits 0x14 mask 0x14, 0x201faf18R, 0x201faf18W clr 0x200 |
| `0xfcfe3a18` | GPIO.PFCAE6 | 0x200fffa4W bits 0x0 mask 0xffff |
| `0xfcfe3a1c` | GPIO.PFCAE7 | 0x200fffa4W bits 0x0 mask 0xfffe |
| `0xfcfe3a20` | GPIO.PFCAE8 | 0x20030c18W bits 0x2800 mask 0x2800, 0x2005579cR, 0x2005579cW, 0x200e5a3cW bits 0x4000 mask 0x4000, 0x200fffa4W bits 0x0 mask 0x7f, 0x201faf18R, 0x201faf18W set 0x80 |
| `0xfcfe3a28` | GPIO.PFCAE10 | 0x200e5a3cW bits 0x0 mask 0x4000, 0x201faf18R, 0x201faf18W clr 0xfff |
| `0xfcfe3a2c` | GPIO.PFCAE11 | 0x2017f884R, 0x2017f884W set 0xf000, 0x2022dc24W bits 0x0 mask 0x7, 0x2022ddd8W bits 0x0 mask 0x600 |
| `0xfcfe7000` | GPIO.PIBC0 | 0x201002ccW=0x0, 0x20100608W=0x30, 0x20100954W |
| `0xfcfe7004` | GPIO.PIBC1 | 0x2004f8ccW bits 0x0 mask 0x1, 0x20051c68W bits 0x2 mask 0x2, 0x200cad84W bits 0x0 mask 0x4, 0x201002ccR, 0x201002ccW set 0x60 clr 0xdf9f, 0x20100608R, 0x20100608W, 0x20100954R, 0x20100954W set 0x60 clr 0xdf9f |
| `0xfcfe7008` | GPIO.PIBC2 | 0x201002ccW=0x0, 0x20100608W=0x8742, 0x20100954W |
| `0xfcfe700c` | GPIO.PIBC3 | 0x201002ccR, 0x201002ccW set 0x4 clr 0xff02, 0x20100608R, 0x20100608W clr 0xff00, 0x20100954R, 0x20100954W set 0x4 clr 0xff02 |
| `0xfcfe7010` | GPIO.PIBC4 | 0x2006c430R, 0x2006c430W, 0x201002ccR, 0x201002ccW set 0xc00 clr 0xf2ff, 0x20100608R, 0x20100608W set 0x6400 clr 0x92ff, 0x20100954R, 0x20100954W set 0xc00 clr 0xf2ff |
| `0xfcfe702c` | GPIO.PIBC11 | 0x20107c04W bits 0x0 mask 0x10 |
| `0xfcfe7104` | GPIO.PBDC1 | 0x20068820R, 0x20068820W set 0x40, 0x200689acR, 0x200689acW set 0x20, 0x200ca5d0R, 0x200ca5d0W set 0x10, 0x200fb994W bits 0x0 mask 0x5e00, 0x200fffa4W bits 0x0 mask 0x2000, 0x201002ccR, 0x201002ccW clr 0xdfff, 0x20100954R, 0x20100954W clr 0xdfff |
| `0xfcfe7108` | GPIO.PBDC2 | 0x2005be40W bits 0x0 mask 0x33, 0x200e5a3cW bits 0x0 mask 0xf40, 0x201002ccW=0x0, 0x20100954W, 0x20100e48W bits 0x0 mask 0x33, 0x20100fb8W bits 0x0 mask 0x33, 0x2020c67cW bits 0x0 mask 0xf000 |
| `0xfcfe710c` | GPIO.PBDC3 | 0x2001efd0W bits 0x0 mask 0x6, 0x2001f1e0W bits 0x0 mask 0x1, 0x200fffa4W bits 0x0 mask 0x80, 0x201002ccR, 0x201002ccW clr 0xff06, 0x20100954R, 0x20100954W clr 0xff06, 0x201faf18R, 0x201faf18W set 0x8 |
| `0xfcfe7110` | GPIO.PBDC4 | 0x20030fb8W bits 0x0 mask 0x3000, 0x20068508R, 0x20068508W set 0x800, 0x200e5a3cW bits 0x0 mask 0xc000, 0x201002ccR, 0x201002ccW clr 0xfeff, 0x20100954R, 0x20100954W clr 0xfeff |
| `0xfcfe7114` | GPIO.PBDC5 | 0x2005d7e8W bits 0x0 mask 0x8, 0x2007b8fcR, 0x2007b8fcW set 0x3, 0x200fffa4W bits 0x0 mask 0x100, 0x20104038W bits 0x0 mask 0x8, 0x201047e0W bits 0x0 mask 0x14 |
| `0xfcfe7118` | GPIO.PBDC6 | 0x200fffa4W bits 0xffff mask 0xffff |
| `0xfcfe711c` | GPIO.PBDC7 | 0x200fffa4W bits 0x0 mask 0xfffe |
| `0xfcfe7120` | GPIO.PBDC8 | 0x20030c18W bits 0x0 mask 0x2800, 0x200e5a3cW bits 0x0 mask 0x4000, 0x200fffa4W bits 0x0 mask 0x7f |
| `0xfcfe7128` | GPIO.PBDC10 | 0x200e5a3cW bits 0x0 mask 0x4000 |
| `0xfcfe712c` | GPIO.PBDC11 | 0x2022dc24W bits 0x0 mask 0x7, 0x2022ddd8W bits 0x0 mask 0x600 |
| `0xfcfe7204` | GPIO.PIPC1 | 0x20068820R, 0x20068820W set 0x40, 0x200689acR, 0x200689acW set 0x20, 0x2006c538R, 0x2006c538W set 0x100, 0x200ca5d0R, 0x200ca5d0W set 0x10, 0x201002ccR, 0x201002ccW=0xff00, 0x20100954R, 0x20100954W=0xff00 |
| `0xfcfe7208` | GPIO.PIPC2 | 0x2005be40W bits 0x33 mask 0x33, 0x200e5a3cW bits 0x740 mask 0xf40, 0x201002ccW=0x0, 0x20100954W, 0x20100e48W bits 0x33 mask 0x33, 0x20100fb8W bits 0x0 mask 0x33, 0x2020c67cW bits 0xf000 mask 0xf000 |
| `0xfcfe720c` | GPIO.PIPC3 | 0x2001efd0W bits 0x6 mask 0x6, 0x2001f1e0W bits 0x1 mask 0x1, 0x200fffa4W bits 0x80 mask 0x80, 0x201002ccR, 0x201002ccW clr 0xff06, 0x20100954R, 0x20100954W clr 0xff06, 0x2017f884R, 0x2017f884W set 0xff00, 0x201faf18R, 0x201faf18W set 0x78 |
| `0xfcfe7210` | GPIO.PIPC4 | 0x20030fb8W bits 0x3000 mask 0x3000, 0x20068508R, 0x20068508W set 0x800, 0x200e5a3cW bits 0x4000 mask 0xc000, 0x201002ccR, 0x201002ccW clr 0xfeff, 0x20100954R, 0x20100954W clr 0xfeff, 0x2017f884R, 0x2017f884W set 0xff |
| `0xfcfe7214` | GPIO.PIPC5 | 0x2007b8fcR, 0x2007b8fcW set 0x3, 0x200fffa4W bits 0x100 mask 0x100, 0x201047e0W bits 0x14 mask 0x14, 0x201faf18R, 0x201faf18W set 0x200 |
| `0xfcfe7218` | GPIO.PIPC6 | 0x200fffa4W bits 0xffff mask 0xffff |
| `0xfcfe721c` | GPIO.PIPC7 | 0x200fffa4W bits 0xfffe mask 0xfffe |
| `0xfcfe7220` | GPIO.PIPC8 | 0x20030c18W bits 0x2800 mask 0x2800, 0x2005579cR, 0x2005579cW, 0x200e5a3cW bits 0x4000 mask 0x4000, 0x200fffa4W bits 0x7f mask 0x7f, 0x201faf18R, 0x201faf18W set 0x80 |
| `0xfcfe7228` | GPIO.PIPC10 | 0x200e5a3cW bits 0x4000 mask 0x4000, 0x201faf18R, 0x201faf18W |
| `0xfcfe722c` | GPIO.PIPC11 | 0x2017f884R, 0x2017f884W set 0xf000, 0x2022dc24W bits 0x7 mask 0x7, 0x2022ddd8W bits 0x600 mask 0x600 |

### MTU2

| Address | Register | Accesses (function, R/W, value) |
|---|---|---|
| `0xfcff0000` | MTU2.TCR_2 | 0x2010237cW=0x20 |
| `0xfcff0001` | MTU2.TMDR_2 | 0x2010237cW=0x0 |
| `0xfcff0002` | MTU2.TIOR_2 | 0x2010237cW=0x0 |
| `0xfcff0004` | MTU2.TIER_2 | 0x2010237cW=0x1 |
| `0xfcff0005` | MTU2.TSR_2 | 0x201023a8W bits 0x0 mask 0x1, 0x20102660W bits 0x0 mask 0x1 |
| `0xfcff0006` | MTU2.TCNT_2 | 0x201023a8W=0x0 |
| `0xfcff0008` | MTU2.TGRA_2 | 0x2010237cW=0xc |
| `0xfcff0200` | MTU2.TCR_3 | 0x20005d80W |
| `0xfcff0201` | MTU2.TCR_4 | 0x20006114W=0x0, 0x201047e0W |
| `0xfcff0202` | MTU2.TMDR_3 | 0x20005d80W |
| `0xfcff0203` | MTU2.TMDR_4 | 0x20006114W=0x0, 0x201047e0W |
| `0xfcff0204` | MTU2.TIORH_3 | 0x20005d80W |
| `0xfcff0205` | MTU2.TIORL_3 | 0x20005d80W |
| `0xfcff0206` | MTU2.TIORH_4 | 0x20006114W=0x0, 0x201047e0W |
| `0xfcff0207` | MTU2.TIORL_4 | 0x20006114W=0x0, 0x201047e0W |
| `0xfcff0208` | MTU2.TIER_3 | 0x20005bc8W=0x0, 0x20005d80W bits 0x1 mask 0x1, 0x2001f1e0W bits 0x8 mask 0x8, 0x200209bcW bits 0x4 mask 0x4, 0x20021e88W bits 0x4 mask 0x4, 0x202e51f4W bits 0x8 mask 0x8 |
| `0xfcff0209` | MTU2.TIER_4 | 0x20005bc8W=0x0, 0x20006114W bits 0x4 mask 0x4, 0x200fc694W bits 0x4 mask 0x4, 0x201047e0W bits 0x1 mask 0x1 |
| `0xfcff0210` | MTU2.TCNT_3 | 0x20005d80W, 0x2001fb14R, 0x20021e88R, 0x202e51f4R |
| `0xfcff0212` | MTU2.TCNT_4 | 0x20006114W=0x0, 0x200fc5f4R, 0x201043b8R, 0x2010453cR, 0x201047e0W |
| `0xfcff0218` | MTU2.TGRA_3 | 0x20005c74R, 0x20005c74W, 0x20005d80W=0x1f40 |
| `0xfcff021c` | MTU2.TGRA_4 | 0x201043b8W, 0x2010453cW |
| `0xfcff0224` | MTU2.TGRC_3 | 0x20021e08R, 0x20021e08W, 0x20021e88W |
| `0xfcff0226` | MTU2.TGRD_3 | 0x202e51f4R, 0x202e51f4W |
| `0xfcff0228` | MTU2.TGRC_4 | 0x200fc5f4W |
| `0xfcff022c` | MTU2.TSR_3 | 0x20005c74W bits 0x0 mask 0x1, 0x20021e08W bits 0x0 mask 0x4 |
| `0xfcff022d` | MTU2.TSR_4 | 0x200fc5f4W bits 0x0 mask 0x4, 0x200fc62cW bits 0x0 mask 0x4, 0x20104168W bits 0x0 mask 0x1, 0x201043b8R, 0x201043b8W bits 0x0 mask 0x1, 0x2010453cR, 0x2010453cW bits 0x0 mask 0x1 |
| `0xfcff0280` | MTU2.TSTR | 0x20005bc8W bits 0x0 mask 0x1, 0x20005bc8W bits 0x0 mask 0x2, 0x20005bc8W bits 0x0 mask 0x40, 0x20005d80W bits 0x40 mask 0x40, 0x20006114W bits 0x80 mask 0x80, 0x200fbb00W bits 0x2 mask 0x2, 0x201023a8W bits 0x4 mask 0x4, 0x20102660W bits 0x0 mask 0x4, 0x201047e0W bits 0x80 mask 0x80 |
| `0xfcff0300` | MTU2.TCR_0 | 0x20005e28W |
| `0xfcff0301` | MTU2.TMDR_0 | 0x20005e28W |
| `0xfcff0302` | MTU2.TIORH_0 | 0x20005e28W |
| `0xfcff0303` | MTU2.TIORL_0 | 0x20005e28W |
| `0xfcff0304` | MTU2.TIER_0 | 0x20005bc8W=0x0, 0x20005e28W |
| `0xfcff0305` | MTU2.TSR_0 | 0x20005ed4W bits 0x0 mask 0x1, 0x20005f34W bits 0x0 mask 0x2, 0x20005f94W bits 0x0 mask 0x4, 0x20005ff4W bits 0x0 mask 0x8, 0x2006bdf0R, 0x200e6158R, 0x201042ecR, 0x2022e474R |
| `0xfcff0306` | MTU2.TCNT_0 | 0x20005e28R, 0x20005e28W, 0x20005ed4R, 0x20005f34R, 0x20005f94R, 0x20005ff4R, 0x20006054R, 0x200060b4R |
| `0xfcff0308` | MTU2.TGRA_0 | 0x20005e28W, 0x20005ed4W |
| `0xfcff030a` | MTU2.TGRB_0 | 0x20005e28W, 0x20005f34W |
| `0xfcff030c` | MTU2.TGRC_0 | 0x20005e28W, 0x20005f94W |
| `0xfcff030e` | MTU2.TGRD_0 | 0x20005e28W, 0x20005ff4W |
| `0xfcff0320` | MTU2.TGRE_0 | 0x20005e28W, 0x20006054W |
| `0xfcff0322` | MTU2.TGRF_0 | 0x20005e28W, 0x200060b4W |
| `0xfcff0325` | MTU2.TSR2_0 | 0x20006054W bits 0x0 mask 0x1, 0x200060b4W bits 0x0 mask 0x2, 0x200f0b94R, 0x201053ccR, 0x20105578R |
| `0xfcff0380` | MTU2.TCR_1 | 0x200fbb00W |
| `0xfcff0381` | MTU2.TMDR_1 | 0x200fbb00W |
| `0xfcff0382` | MTU2.TIOR_1 | 0x200fbb00W |
| `0xfcff0384` | MTU2.TIER_1 | 0x20005bc8W=0x0, 0x200fbb00W bits 0x3 mask 0x3 |
| `0xfcff0385` | MTU2.TSR_1 | 0x200fbbf4W bits 0x0 mask 0x2, 0x200fbf3cW bits 0x0 mask 0x1, 0x200fbf80W bits 0x0 mask 0x2, 0x200fbfc4W bits 0x0 mask 0x1, 0x200fbff4W bits 0x0 mask 0x2 |
| `0xfcff0386` | MTU2.TCNT_1 | 0x200fbb00W, 0x200fbbf4R |
| `0xfcff0388` | MTU2.TGRA_1 | 0x200fbf3cR, 0x200fbf3cW, 0x200fbfc4R, 0x200fbfc4W |
| `0xfcff038a` | MTU2.TGRB_1 | 0x200fbbf4W, 0x200fbf80R, 0x200fbf80W, 0x200fbff4R, 0x200fbff4W |

### OSTM0

| Address | Register | Accesses (function, R/W, value) |
|---|---|---|
| `0xfcfec000` | OSTM0.OSTMnCMP | 0x20106d4cW=0x7d00 |
| `0xfcfec004` | OSTM0.OSTMnCNT | 0x20106d4cR |
| `0xfcfec014` | OSTM0.OSTMnTS | 0x200683f0W=0x1, 0x20106d4cW, 0x20106d4cW=0x1 |
| `0xfcfec018` | OSTM0.OSTMnTT | 0x200683c0W=0x1, 0x20106d4cW, 0x20106d4cW=0x1 |
| `0xfcfec020` | OSTM0.OSTMnCTL | 0x20106d4cW, 0x20106d4cW=0x1 |

### OSTM1

| Address | Register | Accesses (function, R/W, value) |
|---|---|---|
| `0xfcfec404` | OSTM1.OSTMnCNT | 0x20005b40R |
| `0xfcfec414` | OSTM1.OSTMnTS | 0x20005b30W=0x1 |
| `0xfcfec418` | OSTM1.OSTMnTT | 0x20005ae4W, 0x20005ae4W=0x1, 0x20005b10W=0x1, 0x20005b80W=0x1, 0x2006c430W, 0x2006c430W=0x1 |

### DMAC

| Address | Register | Accesses (function, R/W, value) |
|---|---|---|
| `0xe8200000` | DMAC.ch0.N0SA | 0x2006c538W, 0x2006c538W=0x4000000 |
| `0xe8200004` | DMAC.ch0.N0DA | 0x2006c538W=0x204671e0 |
| `0xe8200008` | DMAC.ch0.N0TB | 0x2006c538W=0x9c40 |
| `0xe8200024` | DMAC.ch0.CHSTAT | 0x2006c6ccR |
| `0xe8200028` | DMAC.ch0.CHCTRL | 0x2006c430R, 0x2006c430W set 0x40, 0x2006c538W bits 0x1 mask 0x1, 0x2006c538W bits 0x8 mask 0x8, 0x2006c6ccW bits 0x2 mask 0x2 |
| `0xe820002c` | DMAC.ch0.CHCFG | 0x2006c538W=0x574220 |
| `0xe8200030` | DMAC.ch0.CHITVL | 0x2006c538W=0x0 |
| `0xe8200034` | DMAC.ch0.CHEXT | 0x2006c538W=0x0 |
| `0xe8200040` | DMAC.ch1.N0SA | 0x20103134W |
| `0xe8200044` | DMAC.ch1.N0DA | 0x201030b8W=0x204b7c00 |
| `0xe8200048` | DMAC.ch1.N0TB | 0x201030b8W=0x1dc |
| `0xe8200068` | DMAC.ch1.CHCTRL | 0x2010302cR, 0x2010302cW set 0x62, 0x201030b8W bits 0x8 mask 0x8, 0x20103134R, 0x20103134W set 0x5, 0x20103224W bits 0x2 mask 0x2 |
| `0xe820006c` | DMAC.ch1.CHCFG | 0x201030b8W=0x422401 |
| `0xe8200070` | DMAC.ch1.CHITVL | 0x201030b8W=0x0 |
| `0xe8200074` | DMAC.ch1.CHEXT | 0x201030b8W=0x0 |
| `0xe82000c0` | DMAC.ch3.N0SA | 0x200e5d0cW=0xe820b01c |
| `0xe82000c4` | DMAC.ch3.N0DA | 0x200e5d0cW=0x204ab8c0 |
| `0xe82000c8` | DMAC.ch3.N0TB | 0x200e5d0cW=0x240 |
| `0xe82000cc` | DMAC.ch3.N1SA | 0x200e5d0cW=0xe820b01c |
| `0xe82000d0` | DMAC.ch3.N1DA | 0x200e5d0cW=0x204abb00 |
| `0xe82000d4` | DMAC.ch3.N1TB | 0x200e5d0cW=0x240 |
| `0xe82000e4` | DMAC.ch3.CHSTAT | 0x200e6d60R |
| `0xe82000e8` | DMAC.ch3.CHCTRL | 0x200e6158W bits 0x1 mask 0x1, 0x200e647cW bits 0x2 mask 0x2 |
| `0xe82000ec` | DMAC.ch3.CHCFG | 0x200e5d0cW=0x61122263 |
| `0xe82000f0` | DMAC.ch3.CHITVL | 0x200e5d0cW=0x0 |
| `0xe82000f4` | DMAC.ch3.CHEXT | 0x200e5d0cW=0x0 |
| `0xe8200100` | DMAC.ch4.N0SA | 0x200e5d0cW=0x204abd40 |
| `0xe8200104` | DMAC.ch4.N0DA | 0x200e5d0cW=0xe820b018 |
| `0xe8200108` | DMAC.ch4.N0TB | 0x200e5d0cW=0x240 |
| `0xe820010c` | DMAC.ch4.N1SA | 0x200e5d0cW=0x204abf80 |
| `0xe8200110` | DMAC.ch4.N1DA | 0x200e5d0cW=0xe820b018 |
| `0xe8200114` | DMAC.ch4.N1TB | 0x200e5d0cW=0x240 |
| `0xe8200124` | DMAC.ch4.CHSTAT | 0x200e6f10R |
| `0xe8200128` | DMAC.ch4.CHCTRL | 0x200e6158W bits 0x1 mask 0x1, 0x200e647cW bits 0x2 mask 0x2 |
| `0xe820012c` | DMAC.ch4.CHCFG | 0x200e5d0cW=0x6122226c |
| `0xe8200130` | DMAC.ch4.CHITVL | 0x200e5d0cW=0x0 |
| `0xe8200134` | DMAC.ch4.CHEXT | 0x200e5d0cW=0x0 |
| `0xe8200140` | DMAC.ch5.N0SA | 0x200e5d0cW=0xe820b81c |
| `0xe8200144` | DMAC.ch5.N0DA | 0x200e5d0cW=0x204ac1c0 |
| `0xe8200148` | DMAC.ch5.N0TB | 0x200e5d0cW=0x240 |
| `0xe820014c` | DMAC.ch5.N1SA | 0x200e5d0cW=0xe820b81c |
| `0xe8200150` | DMAC.ch5.N1DA | 0x200e5d0cW=0x204ac400 |
| `0xe8200154` | DMAC.ch5.N1TB | 0x200e5d0cW=0x240 |
| `0xe8200164` | DMAC.ch5.CHSTAT | 0x200e7110R |
| `0xe8200168` | DMAC.ch5.CHCTRL | 0x200e6158W bits 0x1 mask 0x1, 0x200e647cW bits 0x2 mask 0x2 |
| `0xe820016c` | DMAC.ch5.CHCFG | 0x200e5d0cW |
| `0xe8200170` | DMAC.ch5.CHITVL | 0x200e5d0cW=0x0 |
| `0xe8200174` | DMAC.ch5.CHEXT | 0x200e5d0cW=0x0 |
| `0xe82001a4` | DMAC.ch6.CHSTAT | 0x2006c6ccR |
| `0xe82001a8` | DMAC.ch6.CHCTRL | 0x2006c430R, 0x2006c430W set 0x40, 0x2006c430W set 0x5, 0x2006c538W bits 0x8 mask 0x8, 0x2006c6ccW bits 0x2 mask 0x2 |
| `0xe82001c0` | DMAC.ch7.N0SA | 0x20107064W |
| `0xe82001c4` | DMAC.ch7.N0DA | 0x20107064W |
| `0xe82001c8` | DMAC.ch7.N0TB | 0x20107064W |
| `0xe82001cc` | DMAC.ch7.N1SA | 0x20107260W, 0x201072b0W |
| `0xe82001d0` | DMAC.ch7.N1DA | 0x20107260W, 0x201072b0W |
| `0xe82001d4` | DMAC.ch7.N1TB | 0x20107260W, 0x201072b0W |
| `0xe82001e0` | DMAC.ch7.CRTB | 0x20107200R |
| `0xe82001e4` | DMAC.ch7.CHSTAT | 0x20107158R, 0x20107200R, 0x20107260R, 0x201072b0R, 0x2010731cR, 0x20107348R |
| `0xe82001e8` | DMAC.ch7.CHCTRL | 0x20107158R, 0x20107158W bits 0x1 mask 0x1, 0x20107158W bits 0x8 mask 0x8, 0x20107200W bits 0x2 mask 0x2, 0x20107348W bits 0x20 mask 0x20, 0x201073ccR, 0x201073ccW set 0x62 |
| `0xe82001ec` | DMAC.ch7.CHCFG | 0x20107064R, 0x201072b0R |
| `0xe8200300` | DMAC.DCTRL0_7 | 0x200ec604W=0x1 |
| `0xe8200404` | DMAC.ch8.N0DA | 0x200e5d0cW=0x204ac640 |
| `0xe8200424` | DMAC.ch8.CHSTAT | 0x200e721cR |
| `0xe8200428` | DMAC.ch8.CHCTRL | 0x200e5d0cW bits 0x8 mask 0x8, 0x200e6158W bits 0x1 mask 0x1, 0x200e647cW bits 0x2 mask 0x2, 0x200e721cR, 0x200e721cW set 0x60 |
| `0xe820042c` | DMAC.ch8.CHCFG | 0x200e721cR, 0x200e721cW set 0x41000000 |
| `0xe8200440` | DMAC.ch9.N0SA | 0x200e5d0cW=0x204acac0 |
| `0xe8200444` | DMAC.ch9.N0DA | 0x200e5d0cW=0xe820c818 |
| `0xe8200448` | DMAC.ch9.N0TB | 0x200e5d0cW |
| `0xe8200450` | DMAC.ch9.N1DA | 0x200e5d0cW, 0x200e5d0cW=0xe820c818 |
| `0xe8200464` | DMAC.ch9.CHSTAT | 0x200e73d4R |
| `0xe8200468` | DMAC.ch9.CHCTRL | 0x200e5d0cW bits 0x8 mask 0x8, 0x200e6158W bits 0x1 mask 0x1, 0x200e647cW bits 0x2 mask 0x2, 0x200e73d4R, 0x200e73d4W set 0x60 |
| `0xe820046c` | DMAC.ch9.CHCFG | 0x200e73d4R, 0x200e73d4W set 0x41000000 |
| `0xe8200480` | DMAC.ch10.N0SA | 0x201023a8W=0x204b7660 |
| `0xe8200484` | DMAC.ch10.N0DA | 0x201023a8W=0xfcfe3128 |
| `0xe8200488` | DMAC.ch10.N0TB | 0x201023a8W |
| `0xe82004a8` | DMAC.ch10.CHCTRL | 0x2006c430R, 0x2006c430W set 0x1, 0x201023a8W bits 0x1 mask 0x1, 0x201023a8W bits 0x8 mask 0x8, 0x20102660R, 0x20102660W set 0x62 |
| `0xe82004ac` | DMAC.ch10.CHCFG | 0x201026b8W=0x222162 |
| `0xe82004c4` | DMAC.ch11.N0DA | 0x200e5d0cW=0x204acf40 |
| `0xe82004cc` | DMAC.ch11.N1SA | 0x200e5d0cW, 0x200e5d0cW=0xe820d01c |
| `0xe82004d0` | DMAC.ch11.N1DA | 0x200e5d0cW=0x204ad180 |
| `0xe82004d4` | DMAC.ch11.N1TB | 0x200e5d0cW |
| `0xe82004e4` | DMAC.ch11.CHSTAT | 0x200e74bcR |
| `0xe82004e8` | DMAC.ch11.CHCTRL | 0x200e5d0cW bits 0x8 mask 0x8, 0x200e6158W bits 0x1 mask 0x1, 0x200e647cW bits 0x2 mask 0x2, 0x200e74bcR, 0x200e74bcW set 0x60 |
| `0xe82004ec` | DMAC.ch11.CHCFG | 0x200e5d0cW, 0x200e74bcR, 0x200e74bcW set 0x41000000 |
| `0xe82004f0` | DMAC.ch11.CHITVL | 0x200e5d0cW |
| `0xe8200504` | DMAC.ch12.N0DA | 0x200e5d0cW=0x204ad3c0 |
| `0xe820050c` | DMAC.ch12.N1SA | 0x200e5d0cW, 0x200e5d0cW=0xe820d81c |
| `0xe8200510` | DMAC.ch12.N1DA | 0x200e5d0cW=0x204ad600 |
| `0xe8200514` | DMAC.ch12.N1TB | 0x200e5d0cW |
| `0xe8200524` | DMAC.ch12.CHSTAT | 0x200e7584R |
| `0xe8200528` | DMAC.ch12.CHCTRL | 0x200e5d0cW bits 0x8 mask 0x8, 0x200e6158W bits 0x1 mask 0x1, 0x200e647cW bits 0x2 mask 0x2, 0x200e7584R, 0x200e7584W set 0x60 |
| `0xe820052c` | DMAC.ch12.CHCFG | 0x200e5d0cW, 0x200e7584R, 0x200e7584W set 0x41000000 |
| `0xe8200540` | DMAC.ch13.N0SA | 0x2020bd40W, 0x2020c20cW=0xe800c804, 0x2020c550W=0xe800c804 |
| `0xe8200544` | DMAC.ch13.N0DA | 0x2020bd40W, 0x2020c20cW, 0x2020c550W, 0x2020c550W=0x206643a0 |
| `0xe8200548` | DMAC.ch13.N0TB | 0x2020bd40W, 0x2020c20cW, 0x2020c550W |
| `0xe8200568` | DMAC.ch13.CHCTRL | 0x2020bd40W bits 0x1 mask 0x1, 0x2020bd40W bits 0x8 mask 0x8, 0x2020c20cR, 0x2020c20cW set 0x62, 0x2020c550W bits 0x1 mask 0x1, 0x2020c550W bits 0x8 mask 0x8 |
| `0xe820056c` | DMAC.ch13.CHCFG | 0x2020c67cW=0x100265 |
| `0xe8200580` | DMAC.ch14.N0SA | 0x2020bd40W=0x203c7820, 0x2020c20cW=0x203c7820 |
| `0xe8200584` | DMAC.ch14.N0DA | 0x2020bd40W, 0x2020c20cW, 0x2020c20cW=0xe800c804, 0x2020c550W, 0x2020c550W=0xe800c804 |
| `0xe8200588` | DMAC.ch14.N0TB | 0x2020bd40W, 0x2020c20cW |
| `0xe82005a8` | DMAC.ch14.CHCTRL | 0x2020c20cR, 0x2020c20cW set 0x62 |
| `0xe82005ac` | DMAC.ch14.CHCFG | 0x2020c67cW=0x20026e |
| `0xe82005c0` | DMAC.ch15.N0SA | 0x201047e0W=0x204b8020 |
| `0xe82005c4` | DMAC.ch15.N0DA | 0x201047e0W=0xe800880c |
| `0xe82005c8` | DMAC.ch15.N0TB | 0x201043b8W |
| `0xe82005e8` | DMAC.ch15.CHCTRL | 0x201043b8W bits 0x1 mask 0x1, 0x201043b8W bits 0x8 mask 0x8, 0x201044fcR, 0x201044fcW set 0x62 |
| `0xe82005ec` | DMAC.ch15.CHCFG | 0x201047e0W=0x20026f |
| `0xe8200700` | DMAC.DCTRL8_15 | 0x200ec604W=0x1 |
| `0xfcfe1000` | DMARS0 | 0x2006c538W bits 0x3 mask 0xffff |
| `0xfcfe1004` | DMARS1 | 0x200e5d0cW |
| `0xfcfe1008` | DMARS2 | 0x200e5d0cW bits 0xe1 mask 0xffff |
| `0xfcfe100c` | DMARS3 | 0x20107064R, 0x20107064W |
| `0xfcfe1014` | DMARS5 | 0x201026b8R, 0x201026b8W |
| `0xfcfe1018` | DMARS6 | 0x2020bd40R, 0x2020bd40W, 0x2020c20cR, 0x2020c20cW, 0x2020c550R, 0x2020c550W, 0x2020c67cR, 0x2020c67cW |
| `0xfcfe101c` | DMARS7 | 0x201047e0R, 0x201047e0W, 0x2020c67cR, 0x2020c67cW |

### SCIF0

| Address | Register | Accesses (function, R/W, value) |
|---|---|---|
| `0xe8007008` | SCIF0.SCSCR | 0x20020130W, 0x200201dcW bits 0x80 mask 0x80, 0x2002022cW bits 0x0 mask 0x80, 0x200203acW bits 0x0 mask 0x80, 0x20020c4cW, 0x20021e88R, 0x20021e88W set 0x78, 0x20021fb8W bits 0x0 mask 0x80, 0x20023804W bits 0x80 mask 0x80, 0x20024384W bits 0x0 mask 0x80 |
| `0xe800700c` | SCIF0.SCFTDR | 0x200201dcW, 0x20023804W, 0x20024384W |
| `0xe8007010` | SCIF0.SCFSR | 0x20020130R, 0x20020130W clr 0x3, 0x20020130W clr 0x90, 0x200201dcR, 0x200201dcW clr 0x60, 0x200207e0W bits 0x0 mask 0x2, 0x20021a98R, 0x20021cd4R, 0x20022810R, 0x20023184R, 0x20023804R, 0x20023804W clr 0x60, 0x20024384R, 0x20024384W clr 0x60 |
| `0xe8007018` | SCIF0.SCFCR | 0x20020130W=0x30, 0x20020130W=0x6 |
| `0xe800701c` | SCIF0.SCFDR | 0x200207e0R |
| `0xe8007020` | SCIF0.SCSPTR | 0x200209bcR, 0x200209bcW set 0x3 |
| `0xe8007024` | SCIF0.SCLSR | 0x20020130R, 0x20020130W clr 0x1 |

### SCIF1

| Address | Register | Accesses (function, R/W, value) |
|---|---|---|
| `0xe8007808` | SCIF1.SCSCR | 0x20030da8W, 0x20030da8W bits 0x10 mask 0x10, 0x20030da8W bits 0x40 mask 0x40, 0x20030da8W bits 0x8 mask 0x8, 0x20212728W bits 0x0 mask 0x80, 0x202142bcR, 0x202142bcW clr 0xff04, 0x202142bcW=0x0, 0x20214510W bits 0x0 mask 0x80 |
| `0xe800780c` | SCIF1.SCFTDR | 0x20031114W, 0x202124e8W, 0x20212728W, 0x20213ef8W, 0x20214510W |
| `0xe8007810` | SCIF1.SCFSR | 0x20030cc0R, 0x20030cc0W bits 0x0 mask 0x2, 0x20030cc0W clr 0x90, 0x20030da8R, 0x20030da8W clr 0x3, 0x20030da8W clr 0x90, 0x20031114R, 0x20031114W bits 0x0 mask 0x20, 0x202124b0R, 0x202124e8W bits 0x0 mask 0x20, 0x202124e8W bits 0x0 mask 0x40, 0x20212728W bits 0x0 mask 0x20, 0x20212728W bits 0x0 mask 0x40, 0x202135e4R, 0x202142bcR, 0x202142bcW clr 0x90 |
| `0xe8007818` | SCIF1.SCFCR | 0x20030da8W=0x36 |
| `0xe800781c` | SCIF1.SCFDR | 0x20030cc0R |
| `0xe8007820` | SCIF1.SCSPTR | 0x20030fb8R, 0x20030fb8W set 0x3 |
| `0xe8007824` | SCIF1.SCLSR | 0x20030cc0R, 0x20030cc0W clr 0x1, 0x20030da8R, 0x20030da8W clr 0x1, 0x202142bcR, 0x202142bcW clr 0x1 |
| `0xe8007828` | SCIF1.SCEMR | 0x20030da8W |

### SCIF2

| Address | Register | Accesses (function, R/W, value) |
|---|---|---|
| `0xe8008008` | SCIF2.SCSCR | 0x2001efd0R, 0x2001efd0W, 0x2001f454W, 0x20023714W bits 0x80 mask 0x80, 0x2002430cW bits 0x0 mask 0x80, 0x202e51f4R, 0x202e51f4W set 0x78 |
| `0xe800800c` | SCIF2.SCFTDR | 0x2001ff1cW, 0x20023714W, 0x2002430cW |
| `0xe8008010` | SCIF2.SCFSR | 0x2001eee0W bits 0x0 mask 0x2, 0x2001efd0R, 0x2001efd0W clr 0x90, 0x2001ff1cR, 0x2001ff1cW clr 0x60, 0x20022810R, 0x20023184R, 0x20023714R, 0x20023714W clr 0x60, 0x2002430cR, 0x2002430cW clr 0x60 |
| `0xe8008018` | SCIF2.SCFCR | 0x2001efd0W=0x6 |
| `0xe800801c` | SCIF2.SCFDR | 0x2001eee0R, 0x2001efd0R |
| `0xe8008020` | SCIF2.SCSPTR | 0x2001f1e0R, 0x2001f1e0W set 0x3 |
| `0xe8008024` | SCIF2.SCLSR | 0x2001efd0R, 0x2001efd0W clr 0x1 |

### SCIF3

| Address | Register | Accesses (function, R/W, value) |
|---|---|---|
| `0xe8008800` | SCIF3.SCSMR | 0x201047e0W=0x80 |
| `0xe8008804` | SCIF3.SCBRR | 0x201047e0W=0x7 |
| `0xe8008808` | SCIF3.SCSCR | 0x2005d918W=0x20, 0x20104168W=0x50, 0x201043b8W=0xa0, 0x201045c8W=0x0, 0x201047e0W=0x0 |
| `0xe800880c` | SCIF3.SCFTDR | 0x2005d918W bits ? mask 0xff |
| `0xe8008810` | SCIF3.SCFSR | 0x2005dab0R, 0x20104168R, 0x201045c8W bits 0x0 mask 0x2, 0x201047e0R, 0x201047e0W |
| `0xe8008814` | SCIF3.SCFRDR | 0x2005dab0R, 0x201045c8R |
| `0xe8008818` | SCIF3.SCFCR | 0x201047e0W=0x30, 0x201047e0W=0x6 |
| `0xe8008820` | SCIF3.SCSPTR | 0x201047e0R, 0x201047e0W set 0x3 |

### SCIF4

| Address | Register | Accesses (function, R/W, value) |
|---|---|---|
| `0xe8009008` | SCIF4.SCSCR | 0x2007b84cW bits 0x0 mask 0x80, 0x2007b8fcR, 0x2007b8fcW, 0x2007bbb4W=0x0, 0x2007bbfcW bits 0x80 mask 0x80 |
| `0xe800900c` | SCIF4.SCFTDR | 0x2005c82cW, 0x2007b84cW, 0x2007bbfcW |
| `0xe8009010` | SCIF4.SCFSR | 0x2005c82cR, 0x2005c82cW clr 0x60, 0x2005c898W bits 0x0 mask 0x2, 0x2007b684W bits 0x0 mask 0x2, 0x2007b84cR, 0x2007b84cW clr 0x60, 0x2007b8fcR, 0x2007b8fcW bits 0x0 mask 0x1, 0x2007b8fcW bits 0x0 mask 0x2, 0x2007b8fcW clr 0x90, 0x2007bbfcR, 0x2007bbfcW clr 0x60, 0x2007bf8cR |
| `0xe8009018` | SCIF4.SCFCR | 0x2007b8fcW=0x6 |
| `0xe800901c` | SCIF4.SCFDR | 0x2005c898R, 0x2007b684R, 0x2007b8fcR |
| `0xe8009020` | SCIF4.SCSPTR | 0x2007b8fcR, 0x2007b8fcW set 0x3 |
| `0xe8009024` | SCIF4.SCLSR | 0x2007b8fcR, 0x2007b8fcW clr 0x1 |

### SCIF5

| Address | Register | Accesses (function, R/W, value) |
|---|---|---|
| `0xe8009800` | SCIF5.SCSMR | 0x2022dda0W=0x82, 0x2022ddd8W=0x80 |
| `0xe8009804` | SCIF5.SCBRR | 0x2022dda0W=0xcf |
| `0xe8009808` | SCIF5.SCSCR | 0x2001dc78R, 0x2001dc78W set 0x78 clr 0x80, 0x2001dcc4W, 0x2001e03cW bits 0x80 mask 0x80, 0x2001e970W bits 0x0 mask 0x80, 0x2001ea20W bits 0x0 mask 0x80, 0x2001eadcW, 0x200309c0W, 0x20030abcW bits 0x10 mask 0x10, 0x20030abcW bits 0x40 mask 0x40, 0x20030abcW bits 0x8 mask 0x8, 0x202127bcW bits 0x0 mask 0x80, 0x202143ccR, 0x202143ccW clr 0xff04, 0x202143ccW=0x0, 0x2021457cW bits 0x0 mask 0x80, 0x2021df60W bits 0x0 mask 0x80, 0x2022ddd8W=0x0, 0x2022dec4W=0x0, 0x2022dee4W=0x20 |
| `0xe800980c` | SCIF5.SCFTDR | 0x2001e03cW, 0x200310bcW, 0x202124e8W, 0x202127bcW, 0x2021406cW, 0x2021457cW, 0x2021be50W, 0x2021df60W, 0x2022dee4W |
| `0xe8009810` | SCIF5.SCFSR | 0x2001e03cR, 0x2001e03cW clr 0x60, 0x2001eadcR, 0x2001eadcW clr 0x3, 0x2001eadcW clr 0x90, 0x200308a0R, 0x200308a0W bits 0x0 mask 0x2, 0x200308a0W clr 0x90, 0x200309c0R, 0x200309c0W clr 0x3, 0x200309c0W clr 0x90, 0x200310bcR, 0x200310bcW bits 0x0 mask 0x20, 0x202124b0R, 0x202124e8W bits 0x0 mask 0x20, 0x202124e8W bits 0x0 mask 0x40, 0x202127bcW bits 0x0 mask 0x20, 0x202127bcW bits 0x0 mask 0x40, 0x202135e4R, 0x202143ccR, 0x202143ccW clr 0x90, 0x2021be50W bits 0x0 mask 0x20, 0x2021be50W bits 0x0 mask 0x40, 0x2021c7d4R, 0x2021df60W bits 0x0 mask 0x20, 0x2021df60W bits 0x0 mask 0x40, 0x2022ddd8R, 0x2022ddd8W=0x0, 0x2022dee4R, 0x2022dee4W clr 0x60 |
| `0xe8009818` | SCIF5.SCFCR | 0x2001eadcW=0x30, 0x2001eadcW=0x6, 0x200309c0W=0x36, 0x2022ddd8W=0x6 |
| `0xe800981c` | SCIF5.SCFDR | 0x200308a0R, 0x2022df08R |
| `0xe8009820` | SCIF5.SCSPTR | 0x2001db68R, 0x2001db68W set 0x3, 0x20030c18R, 0x20030c18W set 0x3, 0x2022ddd8R, 0x2022ddd8W set 0x3 |
| `0xe8009824` | SCIF5.SCLSR | 0x2001eadcR, 0x2001eadcW clr 0x1, 0x200308a0R, 0x200308a0W clr 0x1, 0x200309c0R, 0x200309c0W clr 0x1, 0x202143ccR, 0x202143ccW clr 0x1 |
| `0xe8009828` | SCIF5.SCEMR | 0x200309c0W |

### SCIF6

| Address | Register | Accesses (function, R/W, value) |
|---|---|---|
| `0xe800a000` | SCIF6.SCSMR | 0x2022dc24W=0x80 |
| `0xe800a008` | SCIF6.SCSCR | 0x2022d8dcW=0xa2, 0x2022d930W, 0x2022d9e8W=0x2, 0x2022d9fcW, 0x2022dc24W=0x0, 0x2022dc24W=0x2 |
| `0xe800a00c` | SCIF6.SCFTDR | 0x2022d8dcW, 0x2022dafcW |
| `0xe800a010` | SCIF6.SCFSR | 0x2022d8dcR, 0x2022d8dcW clr 0x60, 0x2022d930R, 0x2022da3cW bits 0x0 mask 0x2, 0x2022dafcR, 0x2022dafcW clr 0x60, 0x2022dc24R, 0x2022dc24W |
| `0xe800a018` | SCIF6.SCFCR | 0x2022d9fcW=0x0, 0x2022d9fcW=0x4, 0x2022dc24W=0x0, 0x2022dc24W=0x6 |
| `0xe800a01c` | SCIF6.SCFDR | 0x2022d998R, 0x2022da3cR |
| `0xe800a020` | SCIF6.SCSPTR | 0x2022dc24R, 0x2022dc24W set 0x3 |

### RSPI0

| Address | Register | Accesses (function, R/W, value) |
|---|---|---|
| `0xe800c800` | RSPI0.SPCR | 0x2020bcecW=0x0, 0x2020bd24W=0xe8, 0x2020c20cW=0x8, 0x2020c550W=0xe8, 0x2020c67cW=0x0, 0x2020c67cW=0x8 |
| `0xe800c803` | RSPI0.SPSR | 0x2020c550R |
| `0xe800c804` | RSPI0.SPDR | 0x2020bd24W=0xff, 0x2020bd40R |
| `0xe800c80a` | RSPI0.SPBR | 0x2020c67cW=0x3 |
| `0xe800c810` | RSPI0.SPCMD0 | 0x2020c67cW=0xe78c |

### RIIC0

| Address | Register | Accesses (function, R/W, value) |
|---|---|---|
| `0xfcfee000` | RIIC0.ICCR1 | 0x2004f8ccW=0x4c, 0x2004f8ccW=0xcc |
| `0xfcfee004` | RIIC0.ICCR2 | 0x2004f1f4W=0x4, 0x2004f330W=0x8 |
| `0xfcfee008` | RIIC0.ICMR1 | 0x2004f8ccW=0x10 |
| `0xfcfee010` | RIIC0.ICMR3 | 0x2004f8ccW=0x10 |
| `0xfcfee014` | RIIC0.ICFER | 0x2004f8ccW=0x32 |
| `0xfcfee01c` | RIIC0.ICIER | 0x2004f0dcW=0x10, 0x2004f0dcW=0x30, 0x2004f1f4W=0x14, 0x2004f1f4W=0x50, 0x2004f330W=0x18, 0x2004f864W=0x0 |
| `0xfcfee024` | RIIC0.ICSR2 | 0x2004f0dcR, 0x2004f0dcW clr 0xff04, 0x2004f0dcW clr 0xff08, 0x2004f1f4R, 0x2004f1f4W clr 0xff40, 0x2004f330R, 0x2004f330W clr 0xff10 |
| `0xfcfee028` | RIIC0.SARL0 | 0x2004f8ccW=0xa0 |
| `0xfcfee034` | RIIC0.ICBRL | 0x2004f8ccW=0xf7 |
| `0xfcfee038` | RIIC0.ICBRH | 0x2004f8ccW=0xf2 |
| `0xfcfee03c` | RIIC0.ICDRT | 0x2004f0dcW, 0x2004f1f4W |
| `0xfcfee040` | RIIC0.ICDRR | 0x2004f330R |

### RIIC1

| Address | Register | Accesses (function, R/W, value) |
|---|---|---|
| `0xfcfee400` | RIIC1.ICCR1 | 0x200cad84W=0x4c, 0x200cad84W=0xcc |
| `0xfcfee404` | RIIC1.ICCR2 | 0x200caa74W=0x8, 0x200caad0W, 0x200cab9cW=0x8, 0x200cac5cW=0x4 |
| `0xfcfee418` | RIIC1.ICSER | 0x200cad84W=0x8 |
| `0xfcfee41c` | RIIC1.ICIER | 0x200ca73cW=0x14, 0x200ca88cW, 0x200caa74W, 0x200caa74W=0x18, 0x200caad0W=0x10, 0x200caad0W=0x30, 0x200cab9cW=0x18, 0x200cac5cW=0x14, 0x200cb1fcW=0x0 |
| `0xfcfee424` | RIIC1.ICSR2 | 0x200ca73cR, 0x200ca73cW=0x0, 0x200ca88cR, 0x200ca88cW=0x0, 0x200caa74R, 0x200caa74W clr 0xff10, 0x200caad0R, 0x200caad0W clr 0xff04, 0x200caad0W clr 0xff08, 0x200cac5cR, 0x200cac5cW clr 0xff40 |
| `0xfcfee434` | RIIC1.ICBRL | 0x200cad84W=0xf7 |
| `0xfcfee43c` | RIIC1.ICDRT | 0x200caad0W=0x65, 0x200cacdcW |
| `0xfcfee440` | RIIC1.ICDRR | 0x200cab9cR |

### SSIF

| Address | Register | Accesses (function, R/W, value) |
|---|---|---|
| `0xe820b000` | SSIF0.SSICR | 0x200e647cW=0x22b0030 |
| `0xe820b004` | SSIF0.SSISR | 0x200e647cR |
| `0xe820b010` | SSIF0.SSIFCR | 0x200e647cW=0xc0 |
| `0xe820b804` | SSIF1.SSISR | 0x200e647cR |
| `0xe820c804` | SSIF3.SSISR | 0x200e647cR |

### SCUX

| Address | Register | Accesses (function, R/W, value) |
|---|---|---|
| `0xe8209700` | SCUX+0x700 | 0x200e5a3cW=0x0, 0x200e5a3cW=0x1 |
| `0xe820975c` | SCUX+0x75c | 0x200e5a3cW, 0x200e5a3cW=0x4501 |

### ADC

| Address | Register | Accesses (function, R/W, value) |
|---|---|---|
| `0xe8005802` | ADC.ADDRB | 0x201018bcR |
| `0xe8005804` | ADC.ADDRC | 0x201018bcR |
| `0xe8005806` | ADC.ADDRD | 0x201018bcR |
| `0xe8005808` | ADC.ADDRE | 0x201018bcR |
| `0xe800580c` | ADC.ADDRG | 0x201018bcR |
| `0xe8005860` | ADC.ADCSR | 0x200fb994W=0x20bf, 0x200fba34W |

### PWM

| Address | Register | Accesses (function, R/W, value) |
|---|---|---|
| `0xfcff5006` | PWM.+0x6 | 0x2005579cW=0xfe |
| `0xfcff50e0` | PWM.PWCR_1 | 0x2005579cW=0x4 |
| `0xfcff50e4` | PWM.PWPR_1 | 0x2005579cW |
| `0xfcff50e6` | PWM.PWCYR_1 | 0x2005579cW=0x3ff |
| `0xfcff50e8` | PWM.PWBFR_1A | 0x2000e0dcW, 0x2005579cW, 0x200558dcW |

### SPIBSC0

| Address | Register | Accesses (function, R/W, value) |
|---|---|---|
| `0x3fefa000` | SPIBSC0.CMNCR | 0x2005b5e8R, 0x2005b5e8W, 0x2005b9acR, 0x2005b9acW=0x81fff320 |
| `0x3fefa00c` | SPIBSC0.DRCR | 0x2005b5e8R, 0x2005b5e8W, 0x2005b5e8W set 0x200, 0x2005b9acR, 0x2005b9acW set 0x1000000 clr 0x200, 0x2005b9acW set 0x200, 0x2005b9acW=0x0 |
| `0x3fefa010` | SPIBSC0.DRCMR | 0x2005b5e8R, 0x2005b5e8W set 0xeb0000 clr 0x140000 |
| `0x3fefa014` | SPIBSC0.DREAR | 0x2005b5e8R, 0x2005b5e8W clr 0xff0007, 0x2005b9acW=0x1 |
| `0x3fefa01c` | SPIBSC0.DRENR | 0x2005b5e8R, 0x2005b5e8W |
| `0x3fefa020` | SPIBSC0.SMCR | 0x2005b69cW=0x101, 0x2005b69cW=0x5, 0x2005b714W=0x101, 0x2005b714W=0x5, 0x2005b91cW=0x1, 0x2005f7b4W=0x1, 0x2005f7b4W=0x101, 0x2005f7b4W=0x3 |
| `0x3fefa024` | SPIBSC0.SMCMR | 0x2005b69cW, 0x2005b714W, 0x2005b91cW=0x60000, 0x2005b91cW=0xd80000, 0x2005f7b4W=0x10000, 0x2005f7b4W=0x60000 |
| `0x3fefa028` | SPIBSC0.SMADR | 0x2005b91cW |
| `0x3fefa030` | SPIBSC0.SMENR | 0x2005b69cW=0x4000, 0x2005b69cW=0x8, 0x2005b714W=0x4000, 0x2005b714W=0x8, 0x2005b91cW=0x4000, 0x2005b91cW=0x4700, 0x2005f7b4W=0x4000, 0x2005f7b4W=0xc |
| `0x3fefa038` | SPIBSC0.SMRDR0 | 0x2005b69cR, 0x2005b714R |
| `0x3fefa040` | SPIBSC0.SMWDR0 | 0x2005f7b4W=0x200 |
| `0x3fefa048` | SPIBSC0.CMNSR | 0x2005b69cR, 0x2005b714R, 0x2005b91cR, 0x2005f7b4R |
| `0x3fefa058` | SPIBSC0.DRDRENR | 0x2005b5e8R, 0x2005b5e8W set 0x20005 clr 0x10002 |
| `0x3fefa05c` | SPIBSC0.SMDMCR | 0x2005b5e8R, 0x2005b5e8W |

### SPIBSC1

| Address | Register | Accesses (function, R/W, value) |
|---|---|---|
| `0x3fefb000` | SPIBSC1.CMNCR | 0x2005be40R, 0x2005be40W=0x81fff368, 0x20100e48R, 0x20100e48W=0x81fff368 |
| `0x3fefb004` | SPIBSC1.SSLDR | 0x2005be40R, 0x2005be40W, 0x20100e48R, 0x20100e48W |
| `0x3fefb008` | SPIBSC1.SPBCR | 0x2005be40R, 0x2005be40W, 0x20100e48R, 0x20100e48W |
| `0x3fefb00c` | SPIBSC1.DRCR | 0x2005be40R, 0x2005be40W set 0x1000000, 0x2005be40W set 0x200, 0x2005be40W=0x0, 0x20100e48R, 0x20100e48W set 0x1000000 clr 0x200, 0x20100e48W set 0x200, 0x20100e48W=0x0 |
| `0x3fefb014` | SPIBSC1.DREAR | 0x2005be40W=0x1, 0x20100e48W=0x1 |
| `0x3fefb020` | SPIBSC1.SMCR | 0x2005bf80W=0x1, 0x2005bfc0W=0x101, 0x2005bfc0W=0x5, 0x2005c03cW=0x101, 0x2005c03cW=0x5, 0x2005c1f0W=0x101, 0x2005c1f0W=0x3, 0x2005c26cW=0x1, 0x20100f5cW=0x101 |
| `0x3fefb024` | SPIBSC1.SMCMR | 0x2005bf80W, 0x2005bfc0W, 0x2005c03cW, 0x2005c1f0W=0x10000, 0x2005c26cW=0xd80000, 0x20100f5cW |
| `0x3fefb028` | SPIBSC1.SMADR | 0x2005c26cW, 0x20100f5cW=0x100000 |
| `0x3fefb030` | SPIBSC1.SMENR | 0x2005bf80W=0x4000, 0x2005bfc0W=0x4000, 0x2005bfc0W=0xf, 0x2005c03cW=0x4000, 0x2005c03cW=0xf, 0x2005c1f0W=0x4000, 0x2005c1f0W=0xc, 0x2005c26cW=0x4700, 0x20100f5cW=0x4700 |
| `0x3fefb038` | SPIBSC1.SMRDR0 | 0x2005bfc0R, 0x2005c03cR |
| `0x3fefb040` | SPIBSC1.SMWDR0 | 0x2005c1f0W=0x0 |
| `0x3fefb048` | SPIBSC1.CMNSR | 0x2005bf80R, 0x2005bfc0R, 0x2005c03cR, 0x2005c1f0R, 0x2005c26cR |

### ETHER

| Address | Register | Accesses (function, R/W, value) |
|---|---|---|
| `0xe8203000` | ETHER+0x0 | 0x201faeccR, 0x201faeccW set 0x3 |
| `0xe8203010` | ETHER+0x10 | 0x201fb1e8W |
| `0xe8203014` | ETHER+0x14 | 0x201fb1e8W |
| `0xe8203018` | ETHER+0x18 | 0x201fb1e8W |
| `0xe820301c` | ETHER+0x1c | 0x201fb1e8R, 0x201fb1e8W set 0x1 |
| `0xe8203030` | ETHER+0x30 | 0x201fb1e8W |
| `0xe8203034` | ETHER+0x34 | 0x201fb1e8W |
| `0xe8203038` | ETHER+0x38 | 0x201fb0f0R, 0x201fb1e8W |
| `0xe820303c` | ETHER+0x3c | 0x201fb1e8R, 0x201fb1e8W set 0x1 |
| `0xe8203400` | ETHER+0x400 | 0x201faeccR, 0x201faeccW set 0x3, 0x201fb1e8R, 0x201fb1e8W set 0x40 |
| `0xe8203408` | ETHER+0x408 | 0x201fb7d0R, 0x201fb7d0W set 0x3 |
| `0xe8203410` | ETHER+0x410 | 0x201fb1e8R, 0x201fb1e8W set 0x1, 0x201fb69cR, 0x201fb69cW set 0x1 |
| `0xe8203428` | ETHER+0x428 | 0x201fb180R, 0x201fb180W, 0x201fb1e8R, 0x201fb1e8W |
| `0xe8203430` | ETHER+0x430 | 0x201fb180R, 0x201fb1e8R, 0x201fb1e8W |
| `0xe8203438` | ETHER+0x438 | 0x201fb1e8R, 0x201fb1e8W clr 0x3009f |
| `0xe8203448` | ETHER+0x448 | 0x201fb1e8R, 0x201fb1e8W |
| `0xe8203450` | ETHER+0x450 | 0x201fb1e8R, 0x201fb1e8W |
| `0xe8203458` | ETHER+0x458 | 0x201fb1e8R, 0x201fb1e8W set 0x1 |
| `0xe8203460` | ETHER+0x460 | 0x201fb1e8R, 0x201fb1e8W |
| `0xe8203468` | ETHER+0x468 | 0x201fb1e8R, 0x201fb1e8W clr 0x1f00ff, 0x201fb1e8W set 0x70007 |
| `0xe82034e4` | ETHER+0x4e4 | 0x201fb1e8R, 0x201fb1e8W clr 0xc000003f |
| `0xe8203500` | ETHER+0x500 | 0x201fb1e8R, 0x201fb1e8W, 0x201fb8b8R, 0x201fb8b8W set 0x2 |
| `0xe8203508` | ETHER+0x508 | 0x201fb1e8R, 0x201fb1e8W |
| `0xe8203510` | ETHER+0x510 | 0x201fb180R, 0x201fb180W, 0x201fb1e8R, 0x201fb1e8W set 0x11 |
| `0xe8203518` | ETHER+0x518 | 0x201fb180R, 0x201fb1e8R, 0x201fb1e8W clr 0x11 |
| `0xe8203554` | ETHER+0x554 | 0x201fb1e8R, 0x201fb1e8W |
| `0xe8203558` | ETHER+0x558 | 0x201fb1e8R, 0x201fb1e8W |
| `0xe8203564` | ETHER+0x564 | 0x201fb1e8R, 0x201fb1e8W |
| `0xe82035c0` | ETHER+0x5c0 | 0x201fb5a4W |
| `0xe82035c8` | ETHER+0x5c8 | 0x201fb5a4W |
| `0xe8204800` | ETHER+0x1800 | 0x201faeccR, 0x201faeccW set 0x1 |

### CS1 (FPGA)

| Address | Register | Accesses (function, R/W, value) |
|---|---|---|
| `0x04000004` | CS1_FPGA+0x4 | 0x2006c430W=0x55 |

### CS2 (CPLD)

| Address | Register | Accesses (function, R/W, value) |
|---|---|---|
| `0x08000000` | CS2_CPLD+0x0 | 0x20100c5cW=0x10, 0x20100c8cW=0x10, 0x20100dfcR, 0x20100dfcW clr 0x8, 0x20101644R, 0x20101644W, 0x201053ccR, 0x201053ccW set 0x10, 0x20105440R, 0x20105440W clr 0x10, 0x20105578R, 0x20105578W, 0x2020c850R, 0x2020c850W set 0x20, 0x2020c878R, 0x2020c878W set 0x8 |
| `0x08000002` | CS2_CPLD+0x2 | 0x2005bf54R, 0x2005bf54W clr 0x1, 0x20068dbcR, 0x20068dbcW set 0x10, 0x20068f54R, 0x20068f54W set 0x10, 0x2006b068R, 0x2006b068W clr 0x10, 0x2006b068W set 0x8, 0x2006bdf0R, 0x2006bdf0W set 0x10, 0x20100c5cW=0x10, 0x20100c8cW=0x10, 0x20100dfcR, 0x20100dfcW set 0x1, 0x20105578R, 0x20105578W, 0x2017f884R, 0x2017f884W set 0x2 |
| `0x08000004` | CS2_CPLD+0x4 | 0x200fbbf4R, 0x200fbf3cR, 0x200fbf80R, 0x200ff70cR, 0x20100c5cW=0x0, 0x20100c8cW=0x0, 0x201053ccR, 0x20105440R |
| `0x08000006` | CS2_CPLD+0x6 | 0x20100c5cW=0x0, 0x20100c8cW=0x0, 0x20105a04R |
| `0x08000008` | CS2_CPLD+0x8 | 0x200ff900R, 0x20100c5cW=0x0, 0x20100c8cW=0x0 |
| `0x0800000a` | CS2_CPLD+0xa | 0x20100c5cW=0x0, 0x20100c8cW=0x0, 0x2020e280R, 0x20210e3cR |
| `0x0800000c` | CS2_CPLD+0xc | 0x2005bf54R, 0x2005bf54W clr 0x80, 0x20100c5cW=0x0, 0x20100c8cW=0x0, 0x20100dfcR, 0x20100dfcW clr 0x80, 0x20100dfcW set 0x80 |
| `0x0800000e` | CS2_CPLD+0xe | 0x20100c5cW=0x0, 0x20100c8cW=0x0, 0x201025b4W, 0x20102660W=0x0, 0x20102870W=0x1, 0x201028fcW=0x1, 0x20102a80W, 0x20102accW=0x4 |

## Verification

An independent skeptic pass, made by disassembling every cited address with
`arm-none-eabi-objdump` and small tracers (`scratch/fwstudy/02-interrupts-drivers-verify/`:
`dis.sh`, `bl.py`, `regs.py`, `rw.py`). It used no emulator. "Confirmed" means the instructions
at the cited address do what the claim says.

**Key claims**

| # | Claim | Verdict | Notes / change made |
|---|---|---|---|
| 1 | IRQ dispatch is CMSIS/mbed style (HPPIR dummy read, IAR, ID-0 workaround, nested call, EOIR) | Confirmed | 0x200051cc read; literals 0x20411888, GICC/GICD, 0x20410a8c, 0x204f49a8 all as stated. |
| 2 | TYPER.ITLinesNumber forced to 0x12, 608 IDs initialised | Confirmed | `bic 0x1f; orr 0x12` at 0x20105bf0. gic_dist_init loops 32..607. |
| 2a | "608-entry handler table" | **Wrong** | IRQCount at 0x20410a8c is initialised data = **587** (scatter copy 0x20408970 -> 0x20410000) and nothing writes it. The table has 587 slots (2348 B). Fact 1, section 14 and the JSON were corrected. |
| 3 | 73 registrations / 61 distinct IDs, the same set in all releases and v14 | **Overstated / wrong count** | 73 `bl irq_register_handler` sites, but 2 of them (0x20180728/0x20180748, in a VDC5 teardown function) store NULL, so there are 71 installs. The distinct IDs number **67** (the study's own `allver_irq.json` says 67). The ID set across releases is confirmed by the study's scan. For v14, my own extraction of every registration and every `gic_set_priority` call (ID, handler, priority) is byte-identical to E1.50. Handlers and priorities were not compared across the 31 official releases. |
| 4 | SGI0/OSTM0 never get an explicit priority and stay at 0x7c | **Wrong mechanism; conclusion right** | The Thumb RTX kernel writes GICD_IPRIORITYR directly through the pointer at 0x203137fc: `rt_sys_init` 0x202e6a5c for SGI0, and 0x202e6b40 for the ID returned by `os_tick_init`. Each writes 0xff, reads back, subtracts 1 and writes 0xf7, held as 0xf0. Both are still the lowest-priority interrupts in use. Also, the 0x7c default is held as 0x78. Sections 2, 3, 15 and 16 were changed. |
| 5 | SSIPMD_CIM = 0x4501 slaves SSIF1/3 to SSIF0 and SSIF4/5 to SSIF3 | Confirmed | Stored at 0x200e5c64 to 0xE820975C. Decoded with manual 48.3.70: SSI3PMD = 01, SSI4PMD = 01, SSI5PMD = 01, SSI1PMD = 01, SSI2PMD = 00, SSI345EN = SSI012EN = 0. |
| 6 | SSIF RX pins P10_14 / P4_14 / P8_14 / P2_6 | Confirmed (pins); nets [I] | RegWrite16 calls in 0x200e5a3c give alt 2 / 6 / 8 / 4, which match the manual's pin table rows (SSIRxD1, SSIRxD3, SSIDATA4, SSIRxD5). |
| 7 | Port-10 bus (P10_12/13/15, MSB first, ch10 paced by TGIA_2, TGRA_2 = 12) | Confirmed | TCR_2 = 0x20, TGRA_2 = 12, TIER_2 = 1. DMARS5 low = 0x4b = MID 0x12/RID 3 (TGIA_2, Table 9.4). ch10 CHCFG 0x00222162, destination PSR10. Encoder words 0x30000000\|bit<<13 / 0x10001000 / 0x80008000 / 0x80000000 as stated. |
| 8 | DMA ch0 DREQ0 on P1_8, 40000 B from CS1, chain 0 -> 6 -> 10, CS1+4 = 0x55 | Confirmed | P1_8 is set to alt 4. ch0 CHCFG 0x00574220: LVL = 0, HIEN = 1 (rising edge), SDS = 128-bit, source fixed, block mode, DDS = 1024-bit. DMAINT0 sets ch6 SETEN\|STG. DMAINT6 sets ch10 SETEN and writes 0x55 to 0x04000004. |
| 9 | ADC continuous scan AN0-7, AN1/2/3/4/6 kept | Confirmed | ADCSR 0x20bf: MDS = 111 is scan mode over 8 channels and CH = 111 gives AN0-7. The shifts and TX gate are as stated. **Clarified**: the store offsets are relative to 0x20479edc, not 0x20479f36. |
| 10 | P4_11/IRQ3: reset waits up to 0.7 s; a low level resets the radio at once | Confirmed | 0x155cc00 OSTM1 counts. The fail ISR does `gic_disable(35)`, clears IRQRR.3 and calls `wdt_reset_now`. **Added**: `irq3_pdv_arm(0)` selects a rising edge, and standby then rewrites it to low level. |
| 11 | WDT reset: SYSCR2 = 0xef, WRCSR 0x5a5f, WTCNT 0xfe, CKS 7 | Confirmed | SYSCR2 is at 0xfcfe0404. WTCSR is written as 0xa55f and then 0xa57f (TME set). |
| 12 | CI-V busy timers on MTU2 ch3 (+0x260 TGRC, +0xf00 TGRD; priorities 0/0/0x18/8) | Confirmed | The IRQ2 priority is 0x18, as the table says. The claim's "prio 8" refers to GIC 157. |
| 13 | 250 us MTU2 tick and 1 ms OSTM0 RTX tick | Confirmed | TGRA_3 += 8000. The work split, the 8 stream calls, every 10th tick and CMP 32000 are as stated. The firmware's own 32e6 constant shows P0 = 32 MHz is assumed. That 0x201fcd60 is "LAN audio" was not checked. |
| 14 | SCIF baud table and SCIF4 38400, SCIF3 BRR 7 | Confirmed (table and call arguments); P1 = 64 MHz stays [I] | Table bytes match. The front unit calls `scif_set_baud(1,4,3)`. SCSMR3 = 0x80 and SCBRR3 = 7. Every BRR in the table is the exact value for 64 MHz, which makes 64 MHz strongly likely. |
| 15 | SCIF1 P4_12/13, SCIF5 P8_11/13 and P11_9/10, SCIF6 P11_0-2 | Confirmed | The PFC/PFCE/PFCAE values decode to alt 7, 5, 3 and 4 respectively, which match the pin table. |
| 16 | Nothing muxes SCIF0's pins | Not refuted (still [U]) | The bootstrap was checked as well: it touches GPIO only for the port-9 SPI-flash pins. New observation: PMC4 bit 8 (P4_8/IRQ0, also never muxed) is deliberately preserved by the default writers. Open question 1 was extended. |
| 17 | v14 adds no peripheral literals | Confirmed, with a typo fixed | Diffing the changed regions plus the appended block, then scanning for raw and movt values, found 2 raw hits, both Thumb instruction coincidences. The appended block starts at **0x2040a334**, not 0x20409334 (corrected). |
| 18 | RSPI0 1 MHz, SPBR 3, SPCMD0 0xe78c, P2_12-15 alt 2, ch13/14 | Confirmed, but one register was mislabelled | ch14 uses **DMARS7 low = 0x121** (SPTI0), set in `rspi0_init`. DMARS6 high (ch13) is cleared at init and set to 0x122 per transfer in `rspi0_dma_send`. The section 5 table and the JSON were corrected. |
| 19 | PWM1A on P8_8, cycle 0x3ff | Confirmed registers; backlight stays [I] | P8_8 alt 6. PWCR_1 = 4, PWPR_1 = 0, PWCYR_1 = 0x3ff, PWBFR_1A = 0, MSTP30 cleared. |

**Random sample of 18 function entries** (seeded random draw from the JSON, excluding the
`_access_` placeholders): `ostm1_start`, `mtu2_ch1_init`, `gic_cpu_interface_init`,
`vdc5_vline_irq_setup`, `p10bus_send_init_tables`, `sync_scif6_stop`, `gic_set_target`,
`data_scif5_read_fifo`, `riic0_stop`, `data_scif5_civ_enable`, `mtu2_ch0_release_b`,
`gic_enable_interface`, `sdhi_dma_setup`, `civ_usb_rx_byte` and `civ_remote_scif2_init` were
correct. Three were wrong or overstated and have been corrected:

- `vbus_read2` 0x20105a9c is not a plain read. It acts on the level. Downgraded to I.
- `serial_scif_tx_idle` 0x202135e4 names only an MMIO fragment of a much larger routine.
  Downgraded to U.
- `data_scif5_tx_byte2` 0x2021be50 is a frame-send start. Its role was rewritten.

`gic_dist_init`'s "target CPU0" was refined: the byte written is 0x0f.

**Tables checked** (7): `irq_handler_table` and `irq_count` (corrected to 587),
`scif_baud_table` 0x203135c4 (bytes match), `scif_reg_ptrs` 0x203135e8 (first five pairs match),
`gic_base_ptrs` 0x203137fc, `mtu2_ch0_owner_flags` 0x20410000 together with the tick counters
0x20410006/0x20410008, `p10bus_state` 0x204109b8 (+2, +0xa, +0x14 confirmed), and
`pa_sensor_values` (layout right; base clarified).

**Added**: four functions, `vdc5_vline_irq_teardown` 0x201806dc and the Thumb RTX GIC users
0x202e6760, 0x202e6a5c and 0x202e6b40. Open question 5 is resolved.

**Not checked**: the GPIO pin map rows other than those named above, the CS2 CPLD map, the
appendix, the ICFGR edge set, the VDC5/OpenVG/SDHI/ETHER handlers' internals, and every svc net
name (which stay [I]).

<!-- synthesis-notes:start -->
## Synthesis notes (15, cross-study)

Added by the synthesis pass. See README.md for the whole-firmware view.

**Incoming cross-references**
- 01-boot-rtos: power IRQ3/IRQ5/IRQ6 handlers 0x200684e8/0x20068920/0x200687c4; SCIF4 GIC 237-240; RIIC0 GIC 189-194; ETHER IRQ 359; DMAC ch10 handler 0x20102660.
- 05-settings-eeprom-cal: RIIC0 queue 0x2004f454 and read 0x2004f4e8; bit-bang on P1_0/P1_1 (0x20051c68, 0x2004fc54).
- 07-audio-dsp: tick ISR 0x20005c74 polls the seven SSIF pumps; MTU2 helpers 0x20005ed4/0x20005f24; bit helpers 0x20408928/0x20408940.
- 09-dstar-dvdsp: SCIF1 TXI registration at 0x20030f3c (GIC 228) and the SCIF5 TXI dispatcher 0x20030860.
- 11-storage-update: SDHI target layer 0x20107c04 (IRQs 302-304, DMAC ch7); SCIF3/SCIF4 IRQs 233-240 are masked during unit updates.
- 12-front-usb-io: irq_register_handler 0x20106e40, GIC enable/disable 0x20105ccc/0x20105cec, OSTM1 delay 0x20005b90.

**Open questions answered elsewhere**
- Q10, SCIF5/SCIF1 serial-function modes: the CI-V mode is in 04-civ §4 (DATA jack = CI-V feeds mailbox 2); the terminal/access-point DV framing (`L, op, payload, FF`) and GPS/NMEA are in 09-dstar-dvdsp §4-§5.
- Q9, CPLD bits: CS2+0 bit3 = DV-DSP sleep, bit5 = DV-DSP reset, +0xa bit1 = DSP request (09); CS2+6 carries the CP2102N DTR/RTS and port-open lines (12); bit4 of +0 is driven from radio_state+0x60 (08, cpld0_bit4_update).
- Q6, P8_12: UPWS, the USB power switch that the IRQ6 (VBUS on P1_6) handler drives, even with the radio off (12 §5, 14).
- Q3, the 40000-byte FPGA blocks: still open; 08 §6 covers the scope pipeline but not these blocks.

**Conflicts resolved**
- 08 found that FPGA writes are paced by MTU2 ch4 compare C (GIC 161), which matches this doc's timer table.
- LCD backlight: this doc guesses PWM1A on P8_8; 12-front-usb-io shows the backlight level going to the front unit as output register 3. 12's evidence is stronger ([C]). What PWM1A drives remains open.
<!-- synthesis-notes:end -->
