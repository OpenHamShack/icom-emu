/* Selected-release addresses the probe reads, beyond the SDK's hb/firmware.h.
 *
 * Each is cited; "listing" means checked in the 1.42 disassembly on 23 Nov 2026 for this app,
 * "notes" means taken from the note named and not re-checked. The probe only ever READS these,
 * with two exceptions that are writes by design and said so where they are used: the CI-V
 * reply staging (civ_out.c) and the SD-card file RPCs (sdlog.c).
 *
 * Kept here rather than in hb/firmware.h because nothing else uses them yet; a second user
 * should move them there.
 */
#ifndef PROBE_FW142_H
#define PROBE_FW142_H

#include <stdint.h>

#define RD8(a)          (*(volatile uint8_t *)(a))
#define RD16(a)         (*(volatile uint16_t *)(a))
#define RD32(a)         (*(volatile uint32_t *)(a))

/* ---- RZ/A1H peripherals (R01UH0403EJ0700; reads only) ------------------------------------ */
#define CPG_FRQCR       0xFCFE0010u     /* 16-bit; IFC[9:8] CPU divider (6.4.1) */
#define CPG_FRQCR2      0xFCFE0014u     /* 16-bit; GFC[1:0] image-processing divider (6.4.2) */
/* OSTM0 is the RTOS tick in interval mode: CNT counts down from CMP and reloads every tick,
 * so it is not a clock on its own; time comes from hb_clock32() (sdk/runtime/clock.c). */
#define OSTM0_CMP       0xFCFEC000u     /* counts per tick - 1 (ch. 11) */
/* SCIF channel n at 0xE8007000 + 0x800 n (hw/rza1/scif.c). Never read FRDR (+0x14): reading
 * it takes the byte away from the firmware. */
#define SCIF_BASE(n)    (0xE8007000u + 0x800u * (n))
#define SCIF_SMR        0x00            /* CKS[1:0] clock select */
#define SCIF_BRR        0x04            /* bit-rate N */
#define SCIF_SCR        0x08
#define SCIF_FSR        0x10            /* status; reading clears nothing (a 0 write does) */
#define SCIF_FDR        0x1C            /* [12:8] TX FIFO count, [4:0] RX FIFO count */
#define SCIF_LSR        0x24            /* bit 0 ORER overrun */
#define SCIF_EMR        0x28            /* bit 0 ABCS: 8x base clock instead of 16x */

/* ---- RTX kernel (notes/kernel-rtos.md, "RTOS identity"; listing) --------------------------
 * os_tsk {run, new}: the SVC handler loads it at 0x20005750 (literal 0x20005954). The tick
 * counter fw_tick_ms follows it at +8. */
#define RTX_OS_TSK_RUN  HB_ADDR_probe_RTX_OS_TSK_RUN
/* os_active_TCB[os_maxtaskrun], indexed task_id - 1: rt_tsk_create (0x20188174) stores the
 * new TCB at 0x204201a4 + 4 (id - 1); rt_get_TID (0x2018763c) bounds the scan by the u16 at
 * 0x2033602c, 11 in the image. */
#define RTX_ACTIVE_TCB  HB_ADDR_probe_RTX_ACTIVE_TCB
#define RTX_MAXTASKRUN  HB_ADDR_probe_RTX_MAXTASKRUN
/* TCB fields (rt_init_stack 0x2018772c, rt_tsk_create): */
#define TCB_PRIO        0x02            /* u8; 0 only for the idle task (RTX convention) */
#define TCB_ID          0x03            /* u8 task id */
#define TCB_STACK_SIZE  0x26            /* u16 bytes; 0 = the default, below */
#define TCB_SP          0x28            /* saved stack pointer (not current while running) */
#define TCB_STACK       0x2c            /* lowest stack address; RTX's magic word sits there */
#define TCB_PTASK       0x30            /* task entry */
#define RTX_STACKINFO   HB_ADDR_probe_RTX_STACKINFO     /* u16; (v >> 2) & 0x3fff words = default stack */
#define RTX_STACK_MAGIC 0xE25A2EA5u     /* rt_init_stack writes only this: no fill pattern */

/* ---- C heap (notes/memory-map.md; free list layout from the listing of 0x20186bc8) ------- */
#define CHEAP_START     HB_ADDR_probe_CHEAP_START
#define CHEAP_END       HB_ADDR_probe_CHEAP_END
#define CHEAP_FREE_HEAD HB_ADDR_probe_CHEAP_FREE_HEAD     /* -> first free block; block +0 size, +4 next */

/* ---- RAM beyond the firmware's, and ours (notes/memory-map.md, hb/abi.h) ----------------- */
#define GAP_START       0x205DD000u     /* firmware RAM ends with the mode stacks at 0x205dcf60 */
#define GAP_END         0x20600000u     /* the loader starts here */

/* ---- Identity ---------------------------------------------------------------------------- */
/* "IC-7300 Ver\0" then the version, in the running image (sd_update.py reads it the same way);
 * at 0x20069674 in 1.42, found by scanning so another build still reports itself. */
#define BODY_START      0x20005000u
#define BODY_SCAN_END   0x20400000u
#define BODY_VER_142    HB_ADDR_probe_BODY_VER_142
/* What the DSP and FPGA reported at boot, as text: DSP program +0, DSP data +0xd, FPGA +0x1a
 * (notes/firmware-update.md, "the file checks"; notes/front-panel-firmware.md). */
#define DSP_IDENTITY    HB_ADDR_probe_DSP_IDENTITY
/* The front panel's identify reply, bytes 1-3 = "Front CPU" on the version screen, latched
 * once at boot (notes/front-panel-firmware.md, 2026-09-07). */
#define FP_LATCHED      HB_ADDR_probe_FP_LATCHED
/* Diode-matrix scan result (u32) and the region code it gives (byte): literals at 0x2003c7f8
 * and 0x2003c800 (+2), listing; bit layout in notes/diode-matrix.md. */
#define DIODE_SCAN      HB_ADDR_probe_DIODE_SCAN
#define REGION_CODE     HB_ADDR_probe_REGION_CODE
#define CIV_OWN_ADDRESS HB_ADDR_probe_CIV_OWN_ADDRESS
/* EEPROM region 2's RAM mirror: the settings (notes/ui-menu.md, g_nvram_region_table). */
#define EEPROM_MIRROR   HB_ADDR_probe_EEPROM_MIRROR
#define EEPROM_MIRROR_LEN 0x5e0u
/* The active-slot marker in flash, read through the XIP window: the boot loader runs slot B
 * when it holds "SX3765 V1.00-003", else slot A (notes/base-loader.md, step 3). */
#define FLASH_MARKER    0x187f0000u

/* ---- Live receiver state (notes only) --------------------------------------------------- */
#define FP_AF_POT       0x1e            /* front-panel register file offset, raw 0..255 */
#define SQL_LEVEL       HB_ADDR_probe_SQL_LEVEL     /* notes/front-panel-report.md */
#define SQL_OPEN        HB_ADDR_probe_SQL_OPEN     /* notes/front-panel-report.md */
#define SCOPE_MODE      HB_ADDR_probe_SCOPE_MODE     /* g_scope_state_mode, 0..4 (notes/band-scope-state.md) */

#endif
