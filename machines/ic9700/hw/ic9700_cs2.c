/*
 * IC-9700 CS2 external-bus block at 0x08000000: a logging register file.
 *
 * The 9700 firmware's first external-bus device access is byte-wide, at
 * even offsets 0x0-0xe, early in the main image. Nothing about its
 * registers is known yet, so rather than guess behaviour this model stores
 * writes, returns them on reads, and logs every access (RZA1H_DEBUG=cs2) so
 * the register map can be built from what the firmware actually does. Its
 * findings go in machines/ic9700/notes/fpga-cpld-registers.md; behaviour is
 * added here only when a register's meaning is established.
 *
 * Established so far: the Cyclone V configuration handshake (main
 * @0x20101060 drives it after power-on). +0x2 bit 0 is nCONFIG (the CPU
 * drives it); +0x8 reads FPGA status: bit 4 nSTATUS, bit 5 CONF_DONE, bit 3
 * INIT_DONE; +0xc bit 6 is set for the data phase. The firmware waits for
 * nSTATUS high, pulses nCONFIG low until nSTATUS drops, releases it, waits
 * for nSTATUS high, then streams until CONF_DONE and waits for INIT_DONE.
 * The bitstream goes by another path (queued SDRAM buffers), so the model
 * reports a good configuration as soon as the data phase is enabled: the
 * emulated FPGA "is" whatever the board models answer, not that bitstream.
 * SPDX-License-Identifier: GPL-2.0-or-later
 */
#include "qemu/osdep.h"
#include "hw/core/sysbus.h"
#include "qom/object.h"
#include "rza1h_debug.h"
#include "ic9700.h"

OBJECT_DECLARE_SIMPLE_TYPE(IC9700Cs2State, IC9700_CS2)

struct IC9700Cs2State {
    SysBusDevice parent_obj;
    MemoryRegion iomem;
    uint8_t regs[IC9700_CS2_SIZE];
    bool nstatus;       /* FPGA nSTATUS: low while nCONFIG is held low */
    bool configured;    /* CONF_DONE and INIT_DONE */
    bool subcpu_req;    /* sub CPU has data for the main CPU (+0xa bit 1) */
};

#define CS2_CTRL        0x02    /* bit 0: nCONFIG */
#define CS2_FPGA_STAT   0x08
#define   STAT_INIT_DONE  0x08
#define   STAT_NSTATUS    0x10
#define   STAT_CONF_DONE  0x20
#define CS2_CFG         0x0c    /* bit 6: configuration data phase */
#define CS2_STAT2       0x0a    /* bit 1: sub-CPU request (main @0x2020e2c8) */

static uint8_t cs2_fpga_status(IC9700Cs2State *s)
{
    return (s->nstatus ? STAT_NSTATUS : 0) |
           (s->configured ? STAT_CONF_DONE | STAT_INIT_DONE : 0);
}

static uint64_t cs2_read(void *opaque, hwaddr addr, unsigned size)
{
    IC9700Cs2State *s = opaque;
    uint64_t v = 0;

    for (unsigned i = 0; i < size; i++) {
        hwaddr a = (addr + i) % IC9700_CS2_SIZE;
        uint8_t b = a == CS2_FPGA_STAT ? cs2_fpga_status(s) : s->regs[a];

        if (a == CS2_STAT2) {
            b = (b & ~2) | (s->subcpu_req ? 2 : 0);
        }

        v |= (uint64_t)b << (8 * i);
    }
    if ((addr == CS2_FPGA_STAT || addr == CS2_STAT2) && size == 1) {
        return v;   /* polled millions of times; not worth a log line each */
    }
    rza1h_debug("cs2", "rd%u 0x%04" HWADDR_PRIx " -> 0x%" PRIx64,
                size, addr, v);
    return v;
}

static void cs2_write(void *opaque, hwaddr addr, uint64_t v, unsigned size)
{
    IC9700Cs2State *s = opaque;

    rza1h_debug("cs2", "wr%u 0x%04" HWADDR_PRIx " <- 0x%" PRIx64,
                size, addr, v);
    for (unsigned i = 0; i < size; i++) {
        hwaddr a = (addr + i) % IC9700_CS2_SIZE;
        uint8_t b = v >> (8 * i);

        if (a == CS2_CTRL && ((s->regs[a] ^ b) & 1)) {
            /* An nCONFIG edge: low resets the FPGA, high lets it start. */
            s->nstatus = b & 1;
            s->configured = false;
            rza1h_debug("cs2", "FPGA nCONFIG %s", b & 1 ? "released" : "asserted");
        }
        if (a == CS2_CFG && (b & 0x40) && s->nstatus && !s->configured) {
            s->configured = true;
            rza1h_debug("cs2", "FPGA data phase: reporting CONF_DONE/INIT_DONE");
        }
        s->regs[a] = b;
    }
}

static const MemoryRegionOps cs2_ops = {
    .read = cs2_read,
    .write = cs2_write,
    .valid.min_access_size = 1,
    .valid.max_access_size = 4,
    .endianness = DEVICE_LITTLE_ENDIAN,
};

static void cs2_reset(DeviceState *dev)
{
    IC9700Cs2State *s = IC9700_CS2(dev);

    memset(s->regs, 0, IC9700_CS2_SIZE);
    /* Powered and unconfigured: nSTATUS released, CONF_DONE low. */
    s->nstatus = true;
    s->configured = false;
}

/* GPIO in 0: the sub CPU's request line, driven by the RSPI0 peer. */
static void cs2_subcpu_req(void *opaque, int n, int level)
{
    IC9700Cs2State *s = opaque;

    if (s->subcpu_req != !!level) {
        rza1h_debug("cs2", "sub-CPU request %s", level ? "raised" : "dropped");
    }
    s->subcpu_req = level;
}

static void cs2_init(Object *obj)
{
    IC9700Cs2State *s = IC9700_CS2(obj);

    qdev_init_gpio_in(DEVICE(obj), cs2_subcpu_req, 1);
    memory_region_init_io(&s->iomem, obj, &cs2_ops, s, "ic9700.cs2",
                          IC9700_CS2_SIZE);
    sysbus_init_mmio(SYS_BUS_DEVICE(obj), &s->iomem);
}

static void cs2_class_init(ObjectClass *klass, const void *data)
{
    device_class_set_legacy_reset(DEVICE_CLASS(klass), cs2_reset);
}

static const TypeInfo cs2_info = {
    .name = TYPE_IC9700_CS2,
    .parent = TYPE_SYS_BUS_DEVICE,
    .instance_size = sizeof(IC9700Cs2State),
    .instance_init = cs2_init,
    .class_init = cs2_class_init,
};

static void cs2_register(void)
{
    type_register_static(&cs2_info);
}
type_init(cs2_register)
