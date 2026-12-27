/*
 * IC-705 power-management I2C peripherals:
 *   bq25703a  TI BQ25703A battery charger, 7-bit 0x6B (service manual parts list)
 *   max14656  Maxim MAX14656 USB charger detection, 7-bit 0x35
 *
 * 705E140 talks to both on RIIC1 straight after its power-cycle reset, and
 * retries for ever while they NACK (0x6B was retried 144 times in 40 s).
 * Both use the common "register pointer, then auto-increment" I2C pattern.
 * Configuration is stored; status and ADC results follow the board's supplies.
 *
 * BQ25703A reset contents (TI SLUSCU3 register map, 16-bit registers stored
 * LSB first): ManufacturerID 0x2E = 0x40, DeviceID 0x2F = 0x78. The ADC
 * registers describe a stationary 7.6 V 2S pack and either 5 V USB or 13.8 V
 * DC (DC wins when both are present). Charging follows ChargeOption0.CHG_INHIBIT
 * and ChargeCurrent, rather than claiming to charge when software disables it.
 * ADC_START completes immediately. Battery depletion and charge termination
 * are not simulated.
 *
 * MAX14656: detection settled, VBUS valid when a cable is present. The board
 * selects CHGTYP 1 (SDP), 2 (CDP) or 3 (DCP, the historical default). 705E140
 * reads interrupt register 0x01, then status 0x03; its table at 0x202DA1D8 maps
 * these to firmware charger classes 1, 3 and 3. The firmware chooses charging
 * policy; the detector does not impose a charge-current limit itself.
 *
 * SPDX-License-Identifier: GPL-2.0-or-later
 */

#include "qemu/osdep.h"
#include "hw/core/irq.h"
#include "hw/core/qdev.h"
#include "hw/core/qdev-properties.h"
#include "hw/i2c/i2c.h"
#include "qapi/error.h"
#include "qapi/visitor.h"
#include "qemu/module.h"
#include "qom/object.h"

#include "rza1h_debug.h"

#define TYPE_IC705_I2C_REGS "ic705-i2c-regs"
OBJECT_DECLARE_TYPE(Ic705I2cRegs, Ic705I2cRegsClass, IC705_I2C_REGS)

struct Ic705I2cRegsClass {
    I2CSlaveClass parent_class;
    const char *name;
    const uint8_t (*init)[2];       /* {reg, value} pairs, ended by {0, 0} */
    uint8_t (*read)(Ic705I2cRegs *s, uint8_t reg);
};

struct Ic705I2cRegs {
    I2CSlave parent_obj;
    uint8_t regs[256];
    uint8_t ptr;
    bool ptr_set;                   /* first written byte of a transfer is the pointer */
    bool usb_power;
    bool dc_power;
    uint8_t port_type;
};

static const uint8_t bq25703a_init[][2] = {
    { 0x00, 0x0E }, { 0x01, 0x02 },     /* ChargeOption0 = 0x020E (datasheet reset) */
    { 0x2C, 0x4A }, { 0x2D, 0x4A },     /* ADC VBAT, VSYS 7.6 V */
    { 0x2E, 0x40 }, { 0x2F, 0x78 },     /* ManufacturerID, DeviceID */
    { 0, 0 },
};

static const uint8_t max14656_init[][2] = {
    { 0, 0 },
};

static uint8_t bq25703a_read(Ic705I2cRegs *s, uint8_t reg)
{
    bool input = s->usb_power || s->dc_power;
    unsigned current = (s->regs[2] | s->regs[3] << 8) & 0x1fc0;
    bool charging = input && !(s->regs[0] & 1) && current;

    switch (reg) {
    case 0x20:                          /* ChargerStatus, no faults */
        return 0;
    case 0x21:                          /* AC_STAT, IN_FCHRG */
        return (input ? 0x80 : 0) | (charging ? 0x04 : 0);
    case 0x27:                          /* ADCVBUS, 3200 mV + 64 mV/LSB */
        return s->dc_power ? 0xa6 : s->usb_power ? 0x1c : 0;
    case 0x29:                          /* ADCICHG, 64 mA/LSB (ADCIBAT high byte) */
        return charging ? MIN(current / 64, 0x7f) : 0;
    case 0x2b:                          /* ADCIIN, 50 mA/LSB */
        /* Approximate a 90% efficient converter feeding the 7.6 V pack. */
        return charging ? MIN(current * 76000 / ((s->dc_power ? 13800 : 5000) * 9) / 50,
                              0xff) : 0;
    default:
        return s->regs[reg];
    }
}

static uint8_t max14656_read(Ic705I2cRegs *s, uint8_t reg)
{
    if (reg == 0x03) {                  /* STATUS1: VBUS_VALID | CHGTYP */
        return s->usb_power && s->port_type ? 0x10 | s->port_type : 0;
    }
    return s->regs[reg];
}

static int regs_event(I2CSlave *i2c, enum i2c_event event)
{
    Ic705I2cRegs *s = IC705_I2C_REGS(i2c);

    if (event == I2C_START_SEND) {
        s->ptr_set = false;
    }
    return 0;
}

static int regs_send(I2CSlave *i2c, uint8_t data)
{
    Ic705I2cRegs *s = IC705_I2C_REGS(i2c);
    Ic705I2cRegsClass *k = IC705_I2C_REGS_GET_CLASS(s);

    if (!s->ptr_set) {
        s->ptr = data;
        s->ptr_set = true;
    } else {
        rza1h_debug("ic705i2c", "%s: reg %02x <- %02x", k->name, s->ptr, data);
        /* BQ status, ADC results and IDs are read-only. ADCOption.ADC_START
         * self-clears after a one-shot conversion; our fixed inputs are ready. */
        if (k->read != bq25703a_read || s->ptr < 0x20 || s->ptr > 0x2f) {
            s->regs[s->ptr] = (k->read == bq25703a_read && s->ptr == 0x3b) ?
                              data & ~0x40 : data;
        }
        s->ptr++;
    }
    return 0;
}

static uint8_t regs_recv(I2CSlave *i2c)
{
    Ic705I2cRegs *s = IC705_I2C_REGS(i2c);
    Ic705I2cRegsClass *k = IC705_I2C_REGS_GET_CLASS(s);
    uint8_t v = k->read(s, s->ptr);

    rza1h_debug("ic705i2c", "%s: reg %02x -> %02x", k->name, s->ptr, v);
    s->ptr++;
    return v;
}

static void regs_reset(DeviceState *dev)
{
    Ic705I2cRegs *s = IC705_I2C_REGS(dev);
    Ic705I2cRegsClass *k = IC705_I2C_REGS_GET_CLASS(s);
    int i;

    memset(s->regs, 0, sizeof(s->regs));
    for (i = 0; k->init[i][0] || k->init[i][1]; i++) {
        s->regs[k->init[i][0]] = k->init[i][1];
    }
    s->ptr = 0;
    s->ptr_set = false;
}

static const Property regs_props[] = {
    DEFINE_PROP_BOOL("usb-power", Ic705I2cRegs, usb_power, false),
    DEFINE_PROP_BOOL("dc-power", Ic705I2cRegs, dc_power, false),
    DEFINE_PROP_UINT8("port-type", Ic705I2cRegs, port_type, 3),
};

static void bq25703a_get_current(Object *obj, Visitor *v, const char *name,
                                void *opaque, Error **errp)
{
    Ic705I2cRegs *s = IC705_I2C_REGS(obj);
    uint16_t ma = (s->regs[2] | s->regs[3] << 8) & 0x1fc0;

    visit_type_uint16(v, name, &ma, errp);
}

static bool bq25703a_get_inhibit(Object *obj, Error **errp)
{
    return IC705_I2C_REGS(obj)->regs[0] & 1;
}

static void regs_class_init(ObjectClass *oc, const void *data)
{
    I2CSlaveClass *sc = I2C_SLAVE_CLASS(oc);

    sc->event = regs_event;
    sc->send = regs_send;
    sc->recv = regs_recv;
    device_class_set_props(DEVICE_CLASS(oc), regs_props);
    device_class_set_legacy_reset(DEVICE_CLASS(oc), regs_reset);
}

static void bq25703a_class_init(ObjectClass *oc, const void *data)
{
    Ic705I2cRegsClass *k = IC705_I2C_REGS_CLASS(oc);

    k->name = "bq25703a";
    k->init = bq25703a_init;
    k->read = bq25703a_read;
    object_class_property_add(oc, "charge-current-ma", "uint16",
                              bq25703a_get_current, NULL, NULL, NULL);
    object_class_property_add_bool(oc, "charge-inhibited", bq25703a_get_inhibit, NULL);
}

static void max14656_class_init(ObjectClass *oc, const void *data)
{
    Ic705I2cRegsClass *k = IC705_I2C_REGS_CLASS(oc);

    k->name = "max14656";
    k->init = max14656_init;
    k->read = max14656_read;
}

static const TypeInfo ic705_i2c_types[] = {
    {
        .name          = TYPE_IC705_I2C_REGS,
        .parent        = TYPE_I2C_SLAVE,
        .instance_size = sizeof(Ic705I2cRegs),
        .class_size    = sizeof(Ic705I2cRegsClass),
        .class_init    = regs_class_init,
        .abstract      = true,
    }, {
        .name          = "bq25703a",
        .parent        = TYPE_IC705_I2C_REGS,
        .class_init    = bq25703a_class_init,
    }, {
        .name          = "max14656",
        .parent        = TYPE_IC705_I2C_REGS,
        .class_init    = max14656_class_init,
    },
};

DEFINE_TYPES(ic705_i2c_types)
