/*
 * IC-705 FPGA (Cyclone 10CL025) passive-serial configuration, as the main CPU sees it.
 *
 * 705E140 configures the FPGA itself at power-on (0x2011d1d4, reached only when P1_7 reads
 * high). It runs the Altera passive-serial sequence on port 2:
 *   - P2_2 nCONFIG is written through PSR2;
 *   - P2_3 nSTATUS and P2_7 CONF_DONE are read through PPR2.
 * Its states are:
 *   - 0: wait for nSTATUS high, then pull nCONFIG low;
 *   - 1: wait for nSTATUS low, then release nCONFIG;
 *   - 2: wait for nSTATUS high, then DMA the bitstream into RSPI4's SPDR (0x2011d01c,
 *     0x7FFF8 bytes from 0x80000);
 *   - 3: wait for CONF_DONE.
 *
 * nSTATUS follows nCONFIG at once. The real part holds it low for a few microseconds after
 * release, but the firmware polls rather than timing it, so the delay buys nothing.
 * CONF_DONE goes high once "conf-bytes" bitstream bytes have arrived since nCONFIG was
 * released. The real threshold is wherever the configuration data ends inside the padded
 * image. The default sits below the 0x7FFF8 the firmware sends, so CONF_DONE rises during
 * the load, as it does on hardware. CONF_DONE drops again when nCONFIG is pulled low.
 *
 * The device is an SSI peripheral on RSPI4 with no chip select, because passive serial has
 * none. Inputs: GPIO in "nconfig". Outputs: GPIO out "nstatus" and "conf_done".
 *
 * SPDX-License-Identifier: GPL-2.0-or-later
 */

#include "qemu/osdep.h"
#include "hw/ssi/ssi.h"
#include "hw/core/irq.h"
#include "hw/core/qdev.h"
#include "hw/core/qdev-properties.h"
#include "qemu/module.h"
#include "qom/object.h"

#include "rza1h_debug.h"

#define TYPE_IC705_FPGACFG "ic705-fpgacfg"
OBJECT_DECLARE_SIMPLE_TYPE(IC705FpgaCfgState, IC705_FPGACFG)

struct IC705FpgaCfgState {
    SSIPeripheral parent_obj;
    qemu_irq nstatus, conf_done;
    bool nconfig;
    bool done;
    uint32_t bytes;             /* bitstream bytes since nCONFIG was released */
    uint32_t conf_bytes;        /* property: bytes needed before CONF_DONE */
};

static void fpgacfg_nconfig(void *opaque, int n, int level)
{
    IC705FpgaCfgState *s = opaque;

    if (level == s->nconfig) {
        return;
    }
    s->nconfig = level;
    rza1h_debug("fpgacfg", "nCONFIG %d after %u bytes", level, s->bytes);
    s->bytes = 0;
    s->done = false;
    qemu_set_irq(s->conf_done, 0);
    qemu_set_irq(s->nstatus, level);
}

static uint32_t fpgacfg_transfer(SSIPeripheral *dev, uint32_t mosi)
{
    IC705FpgaCfgState *s = IC705_FPGACFG(dev);

    if (!s->nconfig) {
        return 0;
    }
    if (!(s->bytes & 0x1ffff)) {
        rza1h_debug("fpgacfg", "%u bytes", s->bytes);
    }
    if (++s->bytes >= s->conf_bytes && !s->done) {
        s->done = true;
        rza1h_debug("fpgacfg", "CONF_DONE after %u bytes", s->bytes);
        qemu_set_irq(s->conf_done, 1);
    }
    return 0;
}

static void fpgacfg_realize(SSIPeripheral *dev, Error **errp)
{
    IC705FpgaCfgState *s = IC705_FPGACFG(dev);

    qdev_init_gpio_in_named(DEVICE(dev), fpgacfg_nconfig, "nconfig", 1);
    qdev_init_gpio_out_named(DEVICE(dev), &s->nstatus, "nstatus", 1);
    qdev_init_gpio_out_named(DEVICE(dev), &s->conf_done, "conf_done", 1);
}

static void fpgacfg_reset(DeviceState *dev)
{
    IC705FpgaCfgState *s = IC705_FPGACFG(dev);

    /* Powered and unconfigured: nCONFIG pulled up, so nSTATUS high and CONF_DONE low. */
    s->nconfig = true;
    s->done = false;
    s->bytes = 0;
    qemu_set_irq(s->nstatus, 1);
    qemu_set_irq(s->conf_done, 0);
}

static const Property fpgacfg_props[] = {
    DEFINE_PROP_UINT32("conf-bytes", IC705FpgaCfgState, conf_bytes, 0x60000),
};

static void fpgacfg_class_init(ObjectClass *oc, const void *data)
{
    SSIPeripheralClass *k = SSI_PERIPHERAL_CLASS(oc);
    DeviceClass *dc = DEVICE_CLASS(oc);

    k->realize = fpgacfg_realize;
    k->transfer = fpgacfg_transfer;
    k->cs_polarity = SSI_CS_NONE;
    device_class_set_legacy_reset(dc, fpgacfg_reset);
    device_class_set_props(dc, fpgacfg_props);
}

static const TypeInfo fpgacfg_info = {
    .name          = TYPE_IC705_FPGACFG,
    .parent        = TYPE_SSI_PERIPHERAL,
    .instance_size = sizeof(IC705FpgaCfgState),
    .class_init    = fpgacfg_class_init,
};

static void fpgacfg_register_types(void)
{
    type_register_static(&fpgacfg_info);
}

type_init(fpgacfg_register_types)
