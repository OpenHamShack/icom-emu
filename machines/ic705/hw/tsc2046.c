/*
 * TSC2046/ADS7846-style resistive touch-screen controller, driven pin by pin.
 *
 * The IC-705 bit-bangs its touch controller on GPIO port 3 rather than using
 * an RSPI channel. From the service manual (MAIN UNIT 6/8):
 * P3_4 TWDCLC (clock), P3_5 TWDTX (CPU -> controller, DIN), P3_6 TWDRX
 * (controller -> CPU, DOUT), P3_10 TWCS (chip select, active low), P3_11
 * TWBUSY, P3_12 TWPIRQ (pen interrupt, active low). 705E140's driver
 * (0x2008e8c4) clocks a command byte and then spins until BUSY rises, the
 * TSC2046 sequence. The controller's part number is not on the schematic
 * pages read so far; the pinout and the BUSY wait identify the family.
 *
 * Protocol (TSC2046 datasheet, 24-clock conversion):
 *   - CS falls: idle, ready for a command.
 *   - 8 rising DCLK edges latch the command (S, A2-A0, MODE, SER/DFR,
 *     PD1-PD0) from DIN, MSB first; S must be 1.
 *   - BUSY goes high after the 8th clock's falling edge and low on the
 *     next falling edge.
 *   - On the next 12 (MODE=0) or 8 (MODE=1) falling edges DOUT shifts out
 *     the result MSB first, then zeros.
 * A2-A0 select the measurement: 001 Y, 101 X, 011 Z1, 100 Z2 (the others,
 * temperature and battery, read a mid value). Pressure is reported as a
 * plausible firm press.
 *
 * Inputs (named GPIO in): "dclk", "din", "cs". Outputs (named GPIO out):
 * "dout", "busy", "penirq". PENIRQ is low while the panel is touched and
 * the last command left the pen interrupt enabled (PD0 = 0).
 *
 * Touch position is set through QOM: "x" and "y" in screen pixels
 * (0-479, 0-271) and "pressed" (bool). Screen pixels map to raw readings
 * through the calibration the firmware itself uses ("cal", below), so a
 * tap lands where it is aimed.
 *
 * SPDX-License-Identifier: GPL-2.0-or-later
 */

#include "qemu/osdep.h"
#include "hw/core/irq.h"
#include "hw/core/qdev.h"
#include "qapi/error.h"
#include "qapi/visitor.h"
#include "qemu/module.h"
#include "qom/object.h"

#include "rza1h_debug.h"

#define TYPE_TSC2046 "tsc2046-gpio"
OBJECT_DECLARE_SIMPLE_TYPE(Tsc2046State, TSC2046)

#define LCD_W 480
#define LCD_H 272

struct Tsc2046State {
    DeviceState parent_obj;
    qemu_irq dout, busy, penirq;
    bool cs, dclk, din;
    int bit;            /* clocks since CS fell */
    uint8_t cmd;
    uint16_t result;
    int result_bits;
    bool pen_irq_enabled;
    bool pressed;
    uint32_t x, y;
    /* Raw readings at the calibration targets: x at screen x 25 and 454, y at screen y 25
     * and 246. QOM "cal" = "x25,x454,y25,y246" (decimal or 0x hex). */
    int32_t cal[4];
};

/*
 * The defaults are 705E140's own fallback calibration (0x2008d084), which it uses when the
 * EEPROM holds no touch calibration, as ours does not. Its eight values come as four pairs,
 * one per edge, each measured near two corners: 0xE76/0xE79, 0x19D/0x1A2, 0x28B/0x28F and
 * 0xD09/0xD17. Which edge each pair belongs to was settled by reading back the firmware's
 * computed position (0x20380460: x, y as u16 pairs, 9999 when untouched): with these values
 * a press at (40, 38) reads back as (40, 38). Raw X falls left to right; raw Y falls top
 * to bottom.
 */
static const int32_t tsc_default_cal[4] = { 0xe77, 0x1a0, 0xd10, 0x28d };

static uint16_t tsc_measure(Tsc2046State *s, unsigned chan)
{
    /* Linear through the calibration points, which is what the firmware inverts. */
    int32_t xr = s->cal[0] + ((int32_t)s->x - 25) * (s->cal[1] - s->cal[0]) / (454 - 25);
    int32_t yr = s->cal[2] + ((int32_t)s->y - 25) * (s->cal[3] - s->cal[2]) / (246 - 25);

    xr = MIN(MAX(xr, 0), 4095);
    yr = MIN(MAX(yr, 0), 4095);

    if (!s->pressed && (chan == 1 || chan == 5 || chan == 3)) {
        return 0;
    }
    switch (chan) {
    case 5: return xr;          /* X position */
    case 1: return yr;          /* Y position */
    case 3: return 600;         /* Z1: firm press */
    case 4: return s->pressed ? 3500 : 4095;   /* Z2 */
    default: return 2048;
    }
}

static void tsc_update_penirq(Tsc2046State *s)
{
    qemu_set_irq(s->penirq, !(s->pressed && s->pen_irq_enabled));
}

static void tsc_cs(void *opaque, int n, int level)
{
    Tsc2046State *s = opaque;

    s->cs = level;
    if (!level) {
        s->bit = 0;
        s->cmd = 0;
        s->result_bits = 0;
    }
    qemu_set_irq(s->busy, 0);
}

static void tsc_din(void *opaque, int n, int level)
{
    TSC2046(opaque)->din = level;
}

static void tsc_dclk(void *opaque, int n, int level)
{
    Tsc2046State *s = opaque;
    bool rising = level && !s->dclk;
    bool falling = !level && s->dclk;

    s->dclk = level;
    if (s->cs) {
        return;
    }
    if (rising && s->bit < 8) {
        s->cmd = (s->cmd << 1) | s->din;
        /* Leading zeros before the start bit don't count. */
        if (s->bit || s->din) {
            s->bit++;
        }
        if (s->bit == 8) {
            unsigned chan = (s->cmd >> 4) & 7;

            s->result = tsc_measure(s, chan);
            s->result_bits = (s->cmd & 0x08) ? 8 : 12;
            if (s->result_bits == 8) {
                s->result >>= 4;
            }
            s->pen_irq_enabled = !(s->cmd & 1);
            rza1h_debug("tsc2046", "cmd %02x chan %u -> %u", s->cmd, chan, s->result);
        }
    } else if (falling && s->bit >= 8) {
        if (s->bit == 8) {
            qemu_irq_raise(s->busy);
        } else {
            qemu_irq_lower(s->busy);
        }
        if (s->bit >= 9 && s->result_bits) {
            s->result_bits--;
            qemu_set_irq(s->dout, (s->result >> s->result_bits) & 1);
        } else if (s->bit >= 9) {
            qemu_irq_lower(s->dout);
        }
        s->bit++;
        if (s->bit >= 8 + 16) {
            s->bit = 0;     /* ready for the next command in the same CS */
            s->cmd = 0;
        }
    }
    tsc_update_penirq(s);
}

static void tsc_get_u32(Object *obj, Visitor *v, const char *name, void *opaque,
                        Error **errp)
{
    visit_type_uint32(v, name, (uint32_t *)opaque, errp);
}

static void tsc_set_u32(Object *obj, Visitor *v, const char *name, void *opaque,
                        Error **errp)
{
    visit_type_uint32(v, name, (uint32_t *)opaque, errp);
}

static char *tsc_get_cal(Object *obj, Error **errp)
{
    Tsc2046State *s = TSC2046(obj);

    return g_strdup_printf("%#x,%#x,%#x,%#x", s->cal[0], s->cal[1], s->cal[2], s->cal[3]);
}

static void tsc_set_cal(Object *obj, const char *value, Error **errp)
{
    Tsc2046State *s = TSC2046(obj);
    g_auto(GStrv) v = g_strsplit(value, ",", 4);

    if (g_strv_length(v) != 4) {
        error_setg(errp, "cal: want x25,x454,y25,y246");
        return;
    }
    for (int i = 0; i < 4; i++) {
        s->cal[i] = strtol(v[i], NULL, 0);
    }
}

static bool tsc_get_pressed(Object *obj, Error **errp)
{
    return TSC2046(obj)->pressed;
}

static void tsc_set_pressed(Object *obj, bool on, Error **errp)
{
    Tsc2046State *s = TSC2046(obj);

    s->pressed = on;
    rza1h_debug("tsc2046", "%s at %u,%u (pen irq %s)", on ? "press" : "release",
                s->x, s->y, s->pen_irq_enabled ? "enabled" : "disabled");
    tsc_update_penirq(s);
}

static void tsc_reset(DeviceState *dev)
{
    Tsc2046State *s = TSC2046(dev);

    s->cs = true;
    s->bit = 0;
    s->pen_irq_enabled = true;
    qemu_irq_lower(s->busy);
    qemu_irq_lower(s->dout);
    tsc_update_penirq(s);
}

static void tsc_init(Object *obj)
{
    Tsc2046State *s = TSC2046(obj);

    qdev_init_gpio_in_named(DEVICE(obj), tsc_dclk, "dclk", 1);
    qdev_init_gpio_in_named(DEVICE(obj), tsc_din, "din", 1);
    qdev_init_gpio_in_named(DEVICE(obj), tsc_cs, "cs", 1);
    qdev_init_gpio_out_named(DEVICE(obj), &s->dout, "dout", 1);
    qdev_init_gpio_out_named(DEVICE(obj), &s->busy, "busy", 1);
    qdev_init_gpio_out_named(DEVICE(obj), &s->penirq, "penirq", 1);
    object_property_add(obj, "x", "uint32", tsc_get_u32, tsc_set_u32, NULL, &s->x);
    object_property_add(obj, "y", "uint32", tsc_get_u32, tsc_set_u32, NULL, &s->y);
    object_property_add_bool(obj, "pressed", tsc_get_pressed, tsc_set_pressed);
    memcpy(s->cal, tsc_default_cal, sizeof(s->cal));
    object_property_add_str(obj, "cal", tsc_get_cal, tsc_set_cal);
}

static void tsc_class_init(ObjectClass *oc, const void *data)
{
    device_class_set_legacy_reset(DEVICE_CLASS(oc), tsc_reset);
}

static const TypeInfo tsc_info = {
    .name          = TYPE_TSC2046,
    .parent        = TYPE_DEVICE,
    .instance_size = sizeof(Tsc2046State),
    .instance_init = tsc_init,
    .class_init    = tsc_class_init,
};

static void tsc_register_types(void)
{
    type_register_static(&tsc_info);
}

type_init(tsc_register_types)
