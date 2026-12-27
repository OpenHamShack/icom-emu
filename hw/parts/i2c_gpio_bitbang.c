/*
 * i2c-gpio-bitbang: a second I2C master made of two GPIO pins, driving an I2C bus that a
 * controller model already drives.
 *
 * Why it is shared: Icom's settings-EEPROM drivers bit-bang the RIIC0 controller's own pins
 * (SCL P1_0, SDA P1_1) as GPIO for some reads, on both the IC-705 (705E140: 0x2005bc8c start,
 * 0x2005d698 send, 0x2005d0d0 receive) and the IC-9700. With nothing answering on those pins
 * every bit-banged read came back as the idle level. The firmware then never saw its stored
 * settings: the 705's S-meter calibration stayed zero (the meter sat at S9), and the 9700
 * took its factory-defaults path on every boot. Written first as ic705-i2c-bitbang, ported to
 * the 9700, and moved here so both use one device.
 *
 * How: QEMU's bitbang_i2c decodes the pin levels onto the I2CBus given as the "i2c-bus"
 * link, so the same slaves (the at24c EEPROMs) answer either master. The GPIO model's "portN"
 * outputs follow PM as an open-drain line does (released = high), which is what the drivers
 * rely on when they switch SDA between output-low and input.
 *
 * Interface:
 *   - link "i2c-bus" (set before realize): the bus to drive;
 *   - GPIO in "scl", "sda": the pins' levels (wire gpio "portN" outputs here);
 *   - GPIO out "sda-out": the line's SDA level as the slaves leave it (wire to "portN-in");
 *   - list the SDA pin in the gpio's "pin-idle-high" so it reads high before first use.
 *
 * SPDX-License-Identifier: GPL-2.0-or-later
 */

#include "qemu/osdep.h"
#include "hw/core/irq.h"
#include "hw/core/qdev.h"
#include "hw/core/qdev-properties.h"
#include "hw/i2c/bitbang_i2c.h"
#include "hw/i2c/i2c.h"
#include "qapi/error.h"
#include "qemu/module.h"
#include "qom/object.h"

#define TYPE_I2C_GPIO_BITBANG "i2c-gpio-bitbang"
OBJECT_DECLARE_SIMPLE_TYPE(I2cGpioBitbang, I2C_GPIO_BITBANG)

struct I2cGpioBitbang {
    DeviceState parent_obj;
    I2CBus *bus;
    bitbang_i2c_interface bb;
    qemu_irq sda_out;
};

static void bb_line(I2cGpioBitbang *s, int line, int level)
{
    qemu_set_irq(s->sda_out, bitbang_i2c_set(&s->bb, line, level != 0));
}

static void bb_scl(void *opaque, int n, int level)
{
    bb_line(opaque, BITBANG_I2C_SCL, level);
}

static void bb_sda(void *opaque, int n, int level)
{
    bb_line(opaque, BITBANG_I2C_SDA, level);
}

static void bb_realize(DeviceState *dev, Error **errp)
{
    I2cGpioBitbang *s = I2C_GPIO_BITBANG(dev);

    if (!s->bus) {
        error_setg(errp, "i2c-gpio-bitbang: the \"i2c-bus\" link is not set");
        return;
    }
    bitbang_i2c_init(&s->bb, s->bus);
}

static void bb_init(Object *obj)
{
    I2cGpioBitbang *s = I2C_GPIO_BITBANG(obj);

    qdev_init_gpio_in_named(DEVICE(obj), bb_scl, "scl", 1);
    qdev_init_gpio_in_named(DEVICE(obj), bb_sda, "sda", 1);
    qdev_init_gpio_out_named(DEVICE(obj), &s->sda_out, "sda-out", 1);
    object_property_add_link(obj, "i2c-bus", TYPE_I2C_BUS, (Object **)&s->bus,
                             qdev_prop_allow_set_link_before_realize,
                             OBJ_PROP_LINK_STRONG);
}

static void bb_class_init(ObjectClass *oc, const void *data)
{
    DEVICE_CLASS(oc)->realize = bb_realize;
}

static const TypeInfo bb_info = {
    .name          = TYPE_I2C_GPIO_BITBANG,
    .parent        = TYPE_DEVICE,
    .instance_size = sizeof(I2cGpioBitbang),
    .instance_init = bb_init,
    .class_init    = bb_class_init,
};

static void bb_register_types(void)
{
    type_register_static(&bb_info);
}

type_init(bb_register_types)
