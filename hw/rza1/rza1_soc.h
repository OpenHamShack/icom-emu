/*
 * Renesas RZ/A1H SoC container -- the chip, as one device a radio's machine instantiates.
 *
 * Why this exists: the IC-7300, IC-9700 and IC-705 all use the same RZ/A1H, and until
 * 2026-11-21 each radio's machine file built every chip device itself (CPU, GIC, every
 * peripheral, every IRQ wire). Three copies of ~400 lines of wiring drift apart, and any
 * radio-specific behaviour put in a shared model (the IC-7300's front-panel responder lived in
 * scif.c, with firmware RAM addresses that are something else on the other two images) runs on
 * every radio. The SoC owns everything that is the chip; a machine owns the board: which
 * devices hang off which bus, pin idle levels, and responders keyed on its own firmware.
 *
 * The SoC maps everything into one container (its "memory" link, system memory by default)
 * and touches no other global state, so a machine can instantiate it twice -- the IC-7610
 * probably carries a main CPU and a display CPU, both at the same physical addresses.
 *
 * Using it, from a machine's init:
 *
 *     RZA1SocState *soc = RZA1_SOC(object_new(TYPE_RZA1_SOC));
 *     object_property_add_child(OBJECT(machine), "soc", OBJECT(soc));
 *     object_unref(OBJECT(soc));
 *     object_property_set_link(OBJECT(soc), "ram", OBJECT(machine->ram), &error_abort);
 *     (optionally "memory": a container of the machine's own, when it has two SoCs)
 *     ... set child properties: qdev_prop_set_*(soc->gpio, ...), peers on soc->scif[n] ...
 *     qdev_realize(DEVICE(soc), NULL, &error_fatal);
 *     (board RAM/ROM regions a machine creates itself take NULL as owner: the MachineState
 *      is not a device, and memory_region_init_ram() with it as owner aborts -- found by
 *      the IC-9700 port)
 *     ... attach board devices: I2C slaves on rza1h_riic_bus(soc->riic[n]), SSI on
 *         rza1h_rspi_bus(soc->rspi[n]), wires to rza1_soc_irq(soc, ID), MMIO through
 *         rza1_soc_map() ...
 *
 * The children exist from instance_init, under stable QOM names (/machine/soc/gpio,
 * /machine/soc/scif[3], ...), so a machine can set their properties before realize and
 * tools can reach them by path. realize creates the Cortex-A9 and the GIC, maps everything
 * at the chip's addresses and wires every IRQ.
 */
#ifndef HW_RZA1_SOC_H
#define HW_RZA1_SOC_H

#include "hw/core/qdev.h"
#include "hw/core/sysbus.h"
#include "qom/object.h"
#include "qemu/timer.h"
#include "target/arm/cpu-qom.h"

#include "rz_a1h.h"

#define TYPE_RZA1_SOC "rza1-soc"
OBJECT_DECLARE_SIMPLE_TYPE(RZA1SocState, RZA1_SOC)

#define RZA1_SOC_NUM_RIIC 3
#define RZA1_SOC_NUM_OSTM 2
#define RZA1_SOC_NUM_USB 2
#define RZA1_SOC_NUM_SPIBSC 2

struct RZA1SocState {
    DeviceState parent_obj;

    ARMCPU *cpu;
    DeviceState *gic;

    DeviceState *gpio;
    DeviceState *ssif;
    DeviceState *scif[RZA1H_SCIF_COUNT];
    DeviceState *riic[RZA1_SOC_NUM_RIIC];
    DeviceState *sdhi;
    DeviceState *rspi[RZA1H_RSPI_COUNT];
    DeviceState *dmac;
    DeviceState *mtu2;
    DeviceState *ostm[RZA1_SOC_NUM_OSTM];
    DeviceState *spibsc[RZA1_SOC_NUM_SPIBSC];
    DeviceState *wdt;
    DeviceState *stbc;
    DeviceState *l2c;
    DeviceState *vdc5;
    DeviceState *openvg;
    DeviceState *adc;
    DeviceState *mmc;
    DeviceState *usb[RZA1_SOC_NUM_USB];
    DeviceState *ether;         /* NULL unless "has-ether" is set */

    MemoryRegion flash;
    /* Software standby (rza1_soc.c): STBCR1 as a register, so a standby entry is seen. */
    MemoryRegion stbcr1_mr;
    uint8_t stbcr1;
    bool standby_req;
    QEMUTimer *standby_timer;
    MemoryRegion *sysmem;       /* "memory", or system memory when that is unset */
    AddressSpace as;            /* on sysmem, for board devices that touch guest memory */

    /* properties */
    MemoryRegion *memory;
    MemoryRegion *ram;
    char *cpu_type;
    uint32_t num_irq;
    uint64_t flash_base;
    uint64_t flash_size;
    int32_t serial_base;
    int32_t sd_unit;
    bool ether_enabled;
};

/* The GIC input for absolute interrupt ID `id` (the number in the RZ/A1H manual's interrupt
 * table, e.g. 134 for OSTM0). arm_gic's own gpio-in index is the ID minus the 32 SGIs/PPIs
 * that precede the first SPI -- passing the absolute ID straight to qdev_get_gpio_in() was
 * the very first wiring bug this project hit (OSTM0 landed on ID 166), so every caller goes
 * through here. */
qemu_irq rza1_soc_irq(RZA1SocState *s, int id);

/* Map sysbus MMIO region `n` of `dev` into this SoC's address map, at `priority` (or
 * RZA1_SOC_NO_OVERLAP for a plain, non-overlapping mapping). Machines map their board
 * devices through this rather than sysbus_mmio_map(), which only knows system memory. */
#define RZA1_SOC_NO_OVERLAP INT_MIN
void rza1_soc_map(RZA1SocState *s, DeviceState *dev, int n, hwaddr addr, int priority);

/* The SoC's view of memory, for board devices that read or write guest RAM. */
AddressSpace *rza1_soc_address_space(RZA1SocState *s);

#endif
